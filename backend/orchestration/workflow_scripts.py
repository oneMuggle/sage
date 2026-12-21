"""保存式 workflow 脚本（round5 P2 长尾，2026-12-19）。

把可复用的多步骤子代理编排保存为 YAML / JSON 文件（借鉴 deepseek-harness
saved workflows、ZCode dynamic-workflow 保存脚本、pi subagent 工作流
prompts 的 `{previous}` 链）：

.. code-block:: yaml

    name: implement-and-review
    description: worker 实现 → reviewer 审查 → worker 修复
    steps:
      - id: implement
        agent: coder
        prompt: "在调用方目标下实现：{{input}}"
      - id: review
        agent: reviewer
        prompt: "审查上一步实现并给出问题清单：\n{{previous}}"
      - id: fix
        parallel:            # 步骤内并行任务组（可选）
          - agent: coder
            prompt: "按审查意见修复：\n{{previous}}"
          - agent: writer
            prompt: "同步更新文档：\n{{previous}}"

- 占位符：``{{input}}``（run 输入）与 ``{{previous}}``（上一步聚合输出）；
  未知占位符原样保留。
- 发现目录（高→低优先级，按 name 先到先得）：
  ``SAGE_WORKFLOW_SCRIPTS_DIR``（``os.pathsep`` 分隔）→
  ``<workspace_root>/.sage/workflows/`` → ``~/.sage/workflows/``；
  非法文件 warning 跳过，不拖垮发现。
- 运行：``run_workflow_script`` 串行跑各 step，每个 step 的任务组经注入的
  ``dispatch``（ChatDispatcher.dispatch）并发派发（复用编排 lane/审批/事件/
  账本）；进入 run 前可经 ``agent_checker`` 预检 agent 存在且启用。

本模块纯逻辑 + 注入式 dispatch（不直接构造 dispatcher），便于单测。
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Tuple

import yaml

from backend.utils.sage_home import sage_home

logger = logging.getLogger(__name__)

#: 开关环境变量（默认关）与额外脚本目录（os.pathsep 分隔）。
ENV_WORKFLOW_SCRIPTS = "SAGE_WORKFLOW_SCRIPTS"
ENV_WORKFLOW_SCRIPTS_DIR = "SAGE_WORKFLOW_SCRIPTS_DIR"
WORKFLOW_FILE_SUFFIXES = (".yaml", ".yml", ".json")

WORKFLOW_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
STEP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

MAX_STEPS = 16
MAX_PARALLEL_TASKS = 8
MAX_TOTAL_TASKS = 24
MAX_PROMPT_CHARS = 20_000
#: 占位符展开后的 prompt 上限（防止 20k 模板 × 8k input 的多重放大）。
MAX_EXPANDED_PROMPT_CHARS = 20_000
MAX_WORKFLOW_FILE_BYTES = 256 * 1024
MAX_DESCRIPTION_CHARS = 500
MAX_AGENT_ID_CHARS = 64

#: 上下文/输出截断上限（字符）。
MAX_PREVIOUS_CHARS = 8_000
MAX_STEP_OUTPUT_CHARS = 2_000
MAX_OUTPUT_CHARS = 8_000

PLACEHOLDER_INPUT = "{{input}}"
PLACEHOLDER_PREVIOUS = "{{previous}}"
_PLACEHOLDER_RE = re.compile(r"\{\{(input|previous)\}\}")


class WorkflowScriptError(ValueError):
    """workflow 脚本校验 / 运行错误（消息前缀可读可机读）。"""


@dataclass(frozen=True)
class WorkflowTask:
    """workflow 中的单个子任务（agent + prompt 模板）。"""

    agent: str
    prompt: str


@dataclass(frozen=True)
class WorkflowStep:
    """workflow 步骤：单任务（len(tasks)==1）或并行任务组。"""

    id: str
    tasks: Tuple[WorkflowTask, ...]

    @property
    def parallel(self) -> bool:
        return len(self.tasks) > 1


@dataclass(frozen=True)
class WorkflowScript:
    """解析后的 workflow 脚本。"""

    name: str
    description: str
    steps: Tuple[WorkflowStep, ...]
    source: str = "user"

    @property
    def task_count(self) -> int:
        return sum(len(step.tasks) for step in self.steps)


def _require_nonempty_str(value: Any, field: str, *, max_chars: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WorkflowScriptError(f"{field} 必须是非空字符串")
    text = value.strip()
    if len(text) > max_chars:
        raise WorkflowScriptError(f"{field} 超长（{len(text)} > {max_chars}）")
    return text


def _parse_task(raw: Any, where: str) -> WorkflowTask:
    if not isinstance(raw, dict):
        raise WorkflowScriptError(f"{where} 必须是对象 {{agent, prompt}}")
    agent = _require_nonempty_str(
        raw.get("agent"), f"{where}.agent", max_chars=MAX_AGENT_ID_CHARS
    )
    prompt = raw.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise WorkflowScriptError(f"{where}.prompt 必须是非空字符串")
    if len(prompt) > MAX_PROMPT_CHARS:
        raise WorkflowScriptError(
            f"{where}.prompt 超长（{len(prompt)} > {MAX_PROMPT_CHARS}）"
        )
    return WorkflowTask(agent=agent, prompt=prompt)


def parse_workflow_script(
    data: Any, *, source: str = "user", fallback_name: str = ""
) -> WorkflowScript:
    """校验并规范化 workflow 脚本定义（dict → WorkflowScript）。"""
    if not isinstance(data, dict):
        raise WorkflowScriptError("workflow 脚本顶层必须是对象")
    raw_name = data.get("name", fallback_name)
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    if not name or not WORKFLOW_NAME_RE.match(name):
        raise WorkflowScriptError("name 不合规（要求 ^[a-z0-9][a-z0-9_-]{0,63}$）")
    description = data.get("description", "")
    if description is None:
        description = ""
    if not isinstance(description, str):
        raise WorkflowScriptError("description 必须是字符串")
    description = description.strip()[:MAX_DESCRIPTION_CHARS]
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise WorkflowScriptError("steps 必须是非空列表（≥1 步）")
    if len(raw_steps) > MAX_STEPS:
        raise WorkflowScriptError(f"steps 过多（{len(raw_steps)} > {MAX_STEPS}）")
    steps: List[WorkflowStep] = []
    seen_ids = set()
    total_tasks = 0
    for index, raw_step in enumerate(raw_steps):
        where = f"steps[{index}]"
        if not isinstance(raw_step, dict):
            raise WorkflowScriptError(f"{where} 必须是对象")
        raw_id = raw_step.get("id", f"step-{index + 1}")
        if not isinstance(raw_id, str) or not STEP_ID_RE.match(raw_id.strip()):
            raise WorkflowScriptError(
                f"{where}.id 不合规（要求 ^[a-z0-9][a-z0-9_-]{{0,31}}$）"
            )
        step_id = raw_id.strip()
        if step_id in seen_ids:
            raise WorkflowScriptError(f"{where}.id 重复: {step_id}")
        seen_ids.add(step_id)
        raw_parallel = raw_step.get("parallel")
        if raw_parallel is not None:
            if "agent" in raw_step or "prompt" in raw_step:
                raise WorkflowScriptError(
                    f"{where} 不能同时声明 parallel 与 agent/prompt"
                )
            if not isinstance(raw_parallel, list) or not raw_parallel:
                raise WorkflowScriptError(f"{where}.parallel 必须是非空任务列表")
            if len(raw_parallel) > MAX_PARALLEL_TASKS:
                raise WorkflowScriptError(
                    f"{where}.parallel 任务过多（{len(raw_parallel)} > "
                    f"{MAX_PARALLEL_TASKS}）"
                )
            tasks = tuple(
                _parse_task(item, f"{where}.parallel[{item_index}]")
                for item_index, item in enumerate(raw_parallel)
            )
        else:
            tasks = (_parse_task(raw_step, where),)
        total_tasks += len(tasks)
        if total_tasks > MAX_TOTAL_TASKS:
            raise WorkflowScriptError(f"总任务数过多（> {MAX_TOTAL_TASKS}）")
        steps.append(WorkflowStep(id=step_id, tasks=tasks))
    return WorkflowScript(
        name=name, description=description, steps=tuple(steps), source=source
    )


def load_workflow_script_file(path: Path, *, source: str = "user") -> WorkflowScript:
    """读取并校验单个 workflow 脚本文件（YAML / JSON；大小与解析失败报错）。"""
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise WorkflowScriptError(f"无法读取 {path.name}: {exc}") from exc
    if size > MAX_WORKFLOW_FILE_BYTES:
        raise WorkflowScriptError(
            f"{path.name} 过大（{size} > {MAX_WORKFLOW_FILE_BYTES} 字节）"
        )
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise WorkflowScriptError(f"无法读取 {path.name}: {exc}") from exc
    try:
        data = (
            json.loads(text)
            if path.suffix.lower() == ".json"
            else yaml.safe_load(text)
        )
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise WorkflowScriptError(f"{path.name} 解析失败: {exc}") from exc
    return parse_workflow_script(data, source=source, fallback_name=path.stem)


def workflow_search_dirs(
    workspace_root: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> List[Tuple[Path, str]]:
    """发现目录（高→低优先级）：env 目录 → 项目 .sage/workflows → ~/.sage/workflows。"""
    source = env if env is not None else os.environ
    dirs: List[Tuple[Path, str]] = []
    raw_env = source.get(ENV_WORKFLOW_SCRIPTS_DIR) or ""
    for raw_piece in str(raw_env).split(os.pathsep):
        piece = raw_piece.strip()
        if piece:
            dirs.append((Path(piece).expanduser(), "env"))
    if workspace_root:
        dirs.append((Path(workspace_root) / ".sage" / "workflows", "project"))
    try:
        home = sage_home()
    except Exception:  # pragma: no cover — 无 HOME 的极端环境
        home = None
    if home is not None:
        dirs.append((home / "workflows", "user"))
    return dirs


def discover_workflow_scripts(
    workspace_root: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> List[WorkflowScript]:
    """扫描目录并加载全部合法脚本（按 name 去重，高优先级目录先到先得）。"""
    scripts: List[WorkflowScript] = []
    seen_names = set()
    seen_paths = set()
    for directory, source in workflow_search_dirs(workspace_root, env):
        try:
            resolved = directory.resolve()
        except OSError:
            resolved = directory
        if resolved in seen_paths:
            continue
        seen_paths.add(resolved)
        try:
            if not directory.is_dir():
                continue
            entries = sorted(directory.iterdir(), key=lambda item: item.name)
        except OSError as exc:
            logger.debug("workflow 目录不可读 %s: %s", directory, exc)
            continue
        for path in entries:
            if not path.is_file() or path.suffix.lower() not in WORKFLOW_FILE_SUFFIXES:
                continue
            try:
                script = load_workflow_script_file(path, source=source)
            except Exception as exc:  # noqa: BLE001 — 单个坏文件不得拖垮发现
                logger.warning("跳过非法 workflow 脚本 %s: %s", path, exc)
                continue
            if script.name in seen_names:
                continue
            seen_names.add(script.name)
            scripts.append(script)
    return scripts


def find_workflow_script(
    name: str,
    workspace_root: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Optional[WorkflowScript]:
    """按 name 查找脚本（name 形状不合法直接 None；不拼接路径）。"""
    if not isinstance(name, str) or not WORKFLOW_NAME_RE.match(name.strip()):
        return None
    target = name.strip()
    for script in discover_workflow_scripts(workspace_root, env):
        if script.name == target:
            return script
    return None


def expand_prompt(template: str, *, input_text: str, previous: str) -> str:
    """单遍展开 ``{{input}}`` / ``{{previous}}``（未知占位符原样保留）。

    单遍正则替换：注入值里自带的字面量占位符不会被二次展开。
    """

    def _replace(match: re.Match) -> str:
        if match.group(1) == "input":
            return input_text or ""
        return previous or ""

    return _PLACEHOLDER_RE.sub(_replace, template)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


async def run_workflow_script(
    script: WorkflowScript,
    input_text: str = "",
    *,
    dispatch: Callable[[List[Dict[str, str]]], Awaitable[str]],
    agent_checker: Optional[Callable[[str], bool]] = None,
) -> Dict[str, Any]:
    """串行执行 workflow 各 step；每个 step 的任务组经 ``dispatch`` 并发派发。

    Args:
        script: 已校验的 workflow 脚本。
        input_text: 注入 ``{{input}}`` 的输入文本。
        dispatch: ``ChatDispatcher.dispatch(tasks) -> 聚合 markdown`` 同形 callable。
        agent_checker: 可选 agent_id → 是否可派发（存在且启用）；进入 run 前预检。

    Raises:
        WorkflowScriptError: 预检失败 / 某步派发失败（带 step id）。
    """
    if agent_checker is not None:
        for step in script.steps:
            for task in step.tasks:
                if not agent_checker(task.agent):
                    raise WorkflowScriptError(
                        f"unknown_agent: agent {task.agent!r} 不存在或已禁用"
                        f"（step {step.id}）"
                    )
    previous = ""
    step_results: List[Dict[str, Any]] = []
    for step in script.steps:
        tasks = []
        for task in step.tasks:
            goal = expand_prompt(
                task.prompt, input_text=input_text, previous=previous
            )
            if len(goal) > MAX_EXPANDED_PROMPT_CHARS:
                raise WorkflowScriptError(
                    f"prompt_too_long: step {step.id} 展开后 prompt 超长"
                    f"（{len(goal)} > {MAX_EXPANDED_PROMPT_CHARS}）"
                )
            tasks.append({"agent_id": task.agent, "goal": goal})
        try:
            aggregated = await dispatch(tasks)
        except Exception as exc:  # noqa: BLE001 — 归一为 workflow 运行错误
            raise WorkflowScriptError(
                f"workflow_step_failed: step {step.id} 派发失败: {exc}"
            ) from exc
        aggregated_text = (
            aggregated if isinstance(aggregated, str) else str(aggregated or "")
        )
        previous = _truncate(aggregated_text, MAX_PREVIOUS_CHARS)
        step_results.append(
            {
                "id": step.id,
                "parallel": step.parallel,
                "tasks": len(tasks),
                "output": _truncate(aggregated_text, MAX_STEP_OUTPUT_CHARS),
            }
        )
    return {
        "workflow": script.name,
        "steps": step_results,
        "output": _truncate(previous, MAX_OUTPUT_CHARS),
    }
