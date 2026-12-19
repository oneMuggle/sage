"""M10 —— Plan 模板库：模板索引 + 关键词选择 + 骨架填充。

模板以 JSON 存放在本包目录（``plan_templates/*.json``），每个模板形如::

    {
      "id": "bug-fix",
      "name": "缺陷修复",
      "description": "复现定位 → 最小修复 → 回归验证",
      "match_keywords": ["修复", "报错", "bug"],
      "tasks": [
        {
          "id": "t1",
          "goal": "复现并定位问题根因：{request}",
          "acceptance": "给出稳定复现步骤，根因定位到具体文件与函数",
          "depends_on": []
        }
      ]
    }

命中规则刻意保守 —— 宁可漏命中（走原 LLM 分解路径），也不要误套骨架：

- 关键词按子串匹配（ASCII 关键词忽略大小写）；
- 命中数最多的模板胜出；
- 前两名命中数相同 → 判定为歧义，**不命中**；
- 一个都没命中 → 不命中。

模板骨架只决定「步骤数 / 顺序 / 依赖」，具体目标由 LLM 填充；填充失败
（LLM 报错 / 返回不可解析 / 拼不出任务）时调用方回退到原 LLM 分解路径。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: 模板 JSON 所在目录（本包目录）。
TEMPLATE_DIR = Path(__file__).parent

#: goal 文本里的请求占位符。
REQUEST_PLACEHOLDER = "{request}"


@dataclass(frozen=True)
class PlanTemplateTask:
    """模板中的一个步骤。"""

    id: str
    goal: str
    acceptance: str
    depends_on: Tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanTemplate:
    """一份任务分解模板。"""

    id: str
    name: str
    description: str
    match_keywords: Tuple[str, ...]
    tasks: Tuple[PlanTemplateTask, ...]


_TEMPLATE_CACHE: Optional[List[PlanTemplate]] = None


def load_plan_templates(refresh: bool = False) -> List[PlanTemplate]:
    """加载模板库（结果进程内缓存，``refresh=True`` 强制重读）。

    单个模板文件损坏只跳过该文件，不影响其余模板 —— 模板库是优化项，
    不是正确性依赖。
    """
    global _TEMPLATE_CACHE
    if _TEMPLATE_CACHE is not None and not refresh:
        return list(_TEMPLATE_CACHE)

    templates: List[PlanTemplate] = []
    if TEMPLATE_DIR.is_dir():
        for path in sorted(TEMPLATE_DIR.glob("*.json")):
            template = _parse_template_file(path)
            if template is not None:
                templates.append(template)
    _TEMPLATE_CACHE = templates
    logger.info("Plan 模板库加载完成：%d 个模板", len(templates))
    return list(templates)


def _parse_template_file(path: Path) -> Optional[PlanTemplate]:
    """解析单个模板 JSON；结构不合法返回 None（跳过该模板）。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Plan 模板 %s 读取失败，已跳过：%s", path.name, exc)
        return None
    if not isinstance(raw, dict):
        logger.warning("Plan 模板 %s 根节点不是对象，已跳过", path.name)
        return None

    template_id = str(raw.get("id") or "").strip()
    if not template_id:
        logger.warning("Plan 模板 %s 缺少 id，已跳过", path.name)
        return None

    tasks: List[PlanTemplateTask] = []
    for index, item in enumerate(raw.get("tasks") or []):
        if not isinstance(item, dict):
            continue
        goal = str(item.get("goal") or "").strip()
        if not goal:
            continue
        raw_deps = item.get("depends_on")
        deps = raw_deps if isinstance(raw_deps, list) else []
        tasks.append(
            PlanTemplateTask(
                id=str(item.get("id") or f"t{index + 1}").strip(),
                goal=goal,
                acceptance=str(item.get("acceptance") or "").strip(),
                depends_on=tuple(
                    str(dep).strip() for dep in deps if isinstance(dep, str) and dep.strip()
                ),
            )
        )
    if not tasks:
        logger.warning("Plan 模板 %s 没有可用任务，已跳过", path.name)
        return None

    raw_keywords = raw.get("match_keywords")
    keywords = raw_keywords if isinstance(raw_keywords, list) else []
    return PlanTemplate(
        id=template_id,
        name=str(raw.get("name") or template_id),
        description=str(raw.get("description") or ""),
        match_keywords=tuple(
            str(keyword).strip() for keyword in keywords if str(keyword).strip()
        ),
        tasks=tuple(tasks),
    )


def match_plan_template(
    request: str,
    templates: Optional[Sequence[PlanTemplate]] = None,
) -> Optional[PlanTemplate]:
    """按关键词选择模板；未命中或歧义返回 None（走原 LLM 分解路径）。"""
    if not request or not request.strip():
        return None
    candidates = list(templates) if templates is not None else load_plan_templates()
    if not candidates:
        return None

    text = request.lower()
    scored: List[Tuple[int, PlanTemplate]] = []
    for template in candidates:
        hits = sum(
            1 for keyword in template.match_keywords if keyword and keyword.lower() in text
        )
        if hits:
            scored.append((hits, template))
    if not scored:
        return None

    scored.sort(key=lambda item: item[0], reverse=True)
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        logger.info(
            "Plan 模板歧义（%s / %s 各命中 %d 次），不套用模板",
            scored[0][1].id,
            scored[1][1].id,
            scored[0][0],
        )
        return None
    return scored[0][1]


def fill_request(text: str, request: str) -> str:
    """``{request}`` 占位符替换（用 str.replace，避免 .format 遇花括号抛错）。"""
    return text.replace(REQUEST_PLACEHOLDER, request)


def task_title(goal: str) -> str:
    """模板步骤标题：取 goal 首个冒号前的阶段名（无冒号则截断）。"""
    head = goal.split("：", 1)[0].strip() if "：" in goal else goal.strip()
    return (head or goal.strip())[:60]


def render_template_skeleton(template: PlanTemplate, request: str) -> str:
    """把模板渲染成 prompt 里的骨架说明（步骤 / 目标 / 验收 / 依赖）。"""
    lines = [
        f"任务分解模板：{template.name} —— {template.description}",
        "模板骨架（步骤数 / 顺序 / 依赖固定，只填具体目标）：",
    ]
    for index, task in enumerate(template.tasks):
        deps = "、".join(task.depends_on) if task.depends_on else "无"
        lines.append(
            f"{index + 1}. id={task.id} 目标：{fill_request(task.goal, request)}"
        )
        lines.append("   完成定义（验收标准）：{}".format(task.acceptance or "（未指定）"))
        lines.append(f"   依赖：{deps}")
    return "\n".join(lines)


def build_template_prompt(template: PlanTemplate, request: str, base_prompt: str) -> str:
    """在原拆解 prompt 上叠加模板骨架与填充规则。"""
    return f"""{base_prompt}

{render_template_skeleton(template, request)}

Template rules (M10):
T1. The task list MUST follow the skeleton above — same number of steps, same order, same dependencies.
T2. Each task description MUST keep that step's completion definition and add the concrete work for this request.
T3. Do not add, drop, or reorder steps; use the skeleton id as each task's "id".
T4. Keep the JSON output format described above — one task per skeleton step, plus "reasoning".
"""


def build_template_raw_tasks(
    template: PlanTemplate,
    llm_tasks: Optional[Sequence[Dict[str, Any]]],
    request: str,
) -> List[Dict[str, Any]]:
    """模板骨架（顺序 + 依赖）+ LLM 填充（具体描述）→ LLM 原始任务形状。

    返回值走 planner 的 ``sanitize_llm_plan_tasks`` 清洗，与普通 LLM 分解
    路径共用同一套校验（名称 / 描述长度、task_type 白名单、依赖剪枝、
    agent_hint 可派发性）。

    位置对应：LLM 第 i 个任务填进模板第 i 个步骤 —— prompt 里已要求 LLM
    遵循骨架顺序。
    """
    filled = [item for item in (llm_tasks or []) if isinstance(item, dict)]
    if not filled:
        return []

    raw_tasks: List[Dict[str, Any]] = []
    for index, task in enumerate(template.tasks):
        source = filled[index] if index < len(filled) else {}
        parameters = source.get("parameters")
        if not isinstance(parameters, dict):
            parameters = {}
        goal = fill_request(task.goal, request)
        parts = [goal]
        if task.acceptance:
            parts.append(f"完成定义（验收标准）：{task.acceptance}")
        specifics = str(source.get("description") or "").strip()
        if specifics and specifics != goal:
            parts.append(f"具体说明：{specifics}")
        entry: Dict[str, Any] = {
            "id": task.id,
            "title": task_title(task.goal),
            "description": "\n".join(parts),
            "depends_on": list(task.depends_on),
            "task_type": source.get("task_type") or "general",
        }
        if task.acceptance:
            # P2（2026-12-18）：验收标准保留结构化字段（供 task_review /
            # 计划级 reviewer 使用）；description 仍含文本供展示。
            entry["acceptance"] = task.acceptance
        for key in ("agent_hint", "estimated_iterations", "complexity"):
            if key in parameters:
                entry[key] = parameters[key]
        raw_tasks.append(entry)
    return raw_tasks


async def fill_template_plan(
    *,
    template: PlanTemplate,
    request: str,
    base_prompt: str,
    llm_client: Any,
    parse_response: Callable[[str], Any],
    sanitize: Callable[[Any], List[Dict[str, Any]]],
    stream: Optional[Callable[..., Any]] = None,
    progress: Optional[Callable[[str, str], Any]] = None,
) -> Optional[Tuple[List[Dict[str, Any]], str]]:
    """模板骨架 + LLM 填充 → 注册表就绪任务列表。

    任何一环失败（LLM 报错 / 返回不可解析 / 拼不出任务）都返回 ``None``，
    由调用方回退到原 LLM 分解路径 —— 模板命中失败不改变既有行为。
    """
    prompt = build_template_prompt(template, request, base_prompt)
    response: Optional[str] = None
    if (
        stream is not None
        and progress is not None
        and hasattr(llm_client, "chat_stream_events")
    ):
        try:
            response = await stream(prompt, progress)
        except Exception as exc:  # noqa: BLE001 — 流式失败回退非流式
            logger.warning("Plan 模板流式填充失败，回退非流式：%s", exc)
            response = None
    if not response:
        try:
            response = await llm_client.complete(prompt)
        except Exception as exc:  # noqa: BLE001 — 模板路径失败由调用方回退
            logger.warning("Plan 模板 LLM 调用失败：%s", exc)
            return None
    if not response or not isinstance(response, str):
        return None

    parsed = parse_response(response)
    if not parsed:
        return None
    llm_tasks, reasoning = parsed
    raw_tasks = build_template_raw_tasks(template, llm_tasks, request)
    if not raw_tasks:
        return None
    merged = sanitize(raw_tasks)
    if not merged:
        return None
    return merged, f"template:{template.id} | {reasoning}"
