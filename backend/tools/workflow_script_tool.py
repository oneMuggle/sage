"""workflow 脚本工具（round5 P2 长尾，2026-12-19）。

- ``list_workflow_scripts``（READ）：列出保存式 workflow 脚本
  （name / description / steps / source）。
- ``run_workflow_script``：按 name 运行保存式 workflow 脚本 —— 每步经
  ``ChatDispatcher.dispatch`` 走既有编排 lane（权限快照 / 审批 / 事件 / 账本
  全部照常）。异步工具（与 dispatch_subagents 同构：run_loop special-case 走
  ``execute_async``；同步 ``execute`` 返回明确错误）。

仅 multi 编排模式 + ``SAGE_WORKFLOW_SCRIPTS=1`` 时注册（默认关，避免默认
请求多背工具 schema）。权限：未登记 ``TOOL_CAPABILITIES`` → classify_tool
回退 WRITE（与 dispatch_subagents 同门）。
"""

from __future__ import annotations

import inspect
import logging
import os
from typing import Any, Callable, Dict, Mapping, Optional

from backend.domain.risk import RiskClass
from backend.orchestration.workflow_scripts import (
    ENV_WORKFLOW_SCRIPTS,
    WorkflowScriptError,
    discover_workflow_scripts,
    find_workflow_script,
    run_workflow_script,
)
from backend.tools.base import BaseTool, ToolResult, ToolSchema

logger = logging.getLogger(__name__)

#: ``{{input}}`` 注入文本上限（字符）。
MAX_INPUT_CHARS = 8_000


def workflow_scripts_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """读取 ``SAGE_WORKFLOW_SCRIPTS`` 开关（默认关）。"""
    source = env if env is not None else os.environ
    raw = str(source.get(ENV_WORKFLOW_SCRIPTS, "")).strip().lower()
    return raw in ("1", "true", "yes", "on")


class ListWorkflowScriptsTool(BaseTool):
    """只读工具：列出可用的保存式 workflow 脚本。"""

    risk = RiskClass.READ

    def __init__(
        self,
        workspace_root: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        super().__init__()
        self._workspace_root = workspace_root
        self._env = env

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="list_workflow_scripts",
            description=(
                "列出可用的保存式 workflow 脚本（name / description / steps / source）。"
                "workflow 脚本是预先保存的多步骤子代理编排（串行步骤 + 步骤内可选并行"
                "任务组，占位符 {{input}} / {{previous}}），用 "
                "run_workflow_script(name, input) 运行。"
            ),
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        try:
            scripts = discover_workflow_scripts(self._workspace_root, self._env)
        except Exception as exc:  # noqa: BLE001 — 发现失败不得抛进 run_loop
            logger.warning("list_workflow_scripts 发现失败: %s", exc)
            return ToolResult(success=False, error=f"workflow_discovery_failed: {exc}")
        items: list = [
            {
                "name": script.name,
                "description": script.description,
                "steps": [
                    {
                        "id": step.id,
                        "parallel": step.parallel,
                        "tasks": len(step.tasks),
                        "agents": [task.agent for task in step.tasks],
                    }
                    for step in script.steps
                ],
                "source": script.source,
            }
            for script in scripts
        ]
        return ToolResult(success=True, content={"workflows": items, "count": len(items)})


class RunWorkflowScriptTool(BaseTool):
    """异步工具：按 name 运行保存式 workflow 脚本（经 dispatcher.dispatch）。"""

    # 与 dispatch_subagents 同门：动态编排工具，classify_tool 回退 WRITE；
    # 子代理自身权限快照 / 审批照常生效。显式声明避免被误判为 READ 并发池工具。
    risk = RiskClass.WRITE_LOCAL
    # 一次运行会串行占住编排槽做多步派发 —— 禁止进入并行池 / 同轮并发组。
    concurrency_safe = False

    def __init__(
        self,
        dispatcher: Any,
        workspace_root: Optional[str] = None,
        env: Optional[Mapping[str, str]] = None,
        agent_checker: Optional[Callable[[str], bool]] = None,
    ) -> None:
        super().__init__()
        self._dispatcher = dispatcher
        self._workspace_root = workspace_root
        self._env = env
        self._agent_checker = agent_checker

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="run_workflow_script",
            description=(
                "运行保存式 workflow 脚本（先用 list_workflow_scripts 查看可用脚本）。"
                "name 为脚本名；input 提供 {{input}} 占位符内容（可选）。"
                "脚本步骤串行执行，步骤内并行任务组经编排并发派发（子代理照常走"
                "权限与事件），返回各步摘要与最终输出。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "workflow 脚本名（list_workflow_scripts 返回）",
                    },
                    "input": {
                        "type": "string",
                        "maxLength": MAX_INPUT_CHARS,
                        "description": "可选：注入 {{input}} 的输入文本",
                    },
                },
                "required": ["name"],
            },
        )

    def _resolve_workspace_root(self) -> Optional[str]:
        if self._workspace_root:
            return self._workspace_root
        root = getattr(self._dispatcher, "workspace_root", None)
        return str(root) if root else None

    def _resolve_agent_checker(self) -> Optional[Callable[[str], bool]]:
        if self._agent_checker is not None:
            return self._agent_checker
        from backend.orchestration.dispatchable_agent import is_dispatchable_agent

        return is_dispatchable_agent

    async def _dispatch_internal(self, tasks: list) -> str:
        """workflow 步骤派发：ChatDispatcher 支持 internal=True 时不触碰计划
        生命周期（不关闭计划编辑窗口 / 不冻结批准快照 / 不追加计划对账提示）；
        窄签名测试桩无该参数则原样调用。"""
        fn = self._dispatcher.dispatch
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            params = {}
        if "internal" in params:
            return await fn(tasks, internal=True)
        return await fn(tasks)

    async def execute_async(  # noqa: PLR0911 — 参数/查找/运行多出口语义清晰
        self, **kwargs: Any
    ) -> ToolResult:
        """异步执行 —— 各步经 dispatcher.dispatch 派发（事件循环上并发）。"""
        name = kwargs.get("name")
        input_text = kwargs.get("input")
        if input_text is None:
            input_text = ""
        if not isinstance(name, str) or not name.strip():
            return ToolResult(success=False, error="参数错误: name 必须是非空字符串")
        if not isinstance(input_text, str):
            return ToolResult(success=False, error="参数错误: input 必须是字符串")
        if len(input_text) > MAX_INPUT_CHARS:
            return ToolResult(
                success=False,
                error=f"参数错误: input 超长（{len(input_text)} > {MAX_INPUT_CHARS}）",
            )
        script = find_workflow_script(
            name, self._resolve_workspace_root(), self._env
        )
        if script is None:
            return ToolResult(
                success=False,
                error=(
                    f"workflow_not_found: 未找到 workflow 脚本 {name.strip()!r}"
                    "（请先 list_workflow_scripts）"
                ),
            )
        tool_call_id = kwargs.get("_tool_call_id")
        if tool_call_id:
            notify = getattr(self._dispatcher, "notify_tool_call", None)
            if callable(notify):
                notify(str(tool_call_id))
        try:
            content: Dict[str, Any] = await run_workflow_script(
                script,
                input_text,
                dispatch=self._dispatch_internal,
                agent_checker=self._resolve_agent_checker(),
            )
        except WorkflowScriptError as exc:
            return ToolResult(success=False, error=f"workflow_failed: {exc}")
        except Exception as exc:  # noqa: BLE001 — 错误回传 conductor 决策
            logger.exception("run_workflow_script 失败: %s", name)
            return ToolResult(success=False, error=f"workflow_failed: {exc}")
        return ToolResult(success=True, content=content)

    def execute(self, **kwargs: Any) -> ToolResult:
        """同步调用不可行（各步 dispatch 需在事件循环上并发）—— 返回明确错误。"""
        return ToolResult(
            success=False,
            error=(
                "run_workflow_script 是异步工具，必须经 run_loop 的 "
                "execute_async special-case 调用"
            ),
        )


def register_workflow_script_tools(
    agent: Any,
    dispatcher: Any,
    workspace_root: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
) -> bool:
    """按 ``SAGE_WORKFLOW_SCRIPTS`` 门控给编排 conductor 注册 workflow 脚本工具。

    开启时注册 ``list_workflow_scripts`` / ``run_workflow_script`` 并把两名字
    追加进 profile 工具白名单（若存在白名单）；默认关闭（不注册）。返回是否注册。
    """
    if not workflow_scripts_enabled(env):
        return False
    registry = getattr(agent, "tool_registry", None)
    if registry is None:
        return False
    registry.register(
        ListWorkflowScriptsTool(workspace_root=workspace_root, env=env)
    )
    registry.register(
        RunWorkflowScriptTool(dispatcher, workspace_root=workspace_root, env=env)
    )
    profile = getattr(agent, "profile", None)
    if isinstance(profile, dict) and profile.get("tools") is not None:
        profile["tools"].append("list_workflow_scripts")
        profile["tools"].append("run_workflow_script")
    return True
