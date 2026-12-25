"""
In-loop Agent tool — spawn focused read-only sub-agents.

Adapts claw-code's ``execute_agent`` pattern to Sage: the primary agent can
delegate a focused investigation to a sub-agent via the ``agent`` tool. The
sub-agent runs a full ReAct loop (``SageAgent.run_loop``) on a worker thread
(the tool call is synchronous from the loop's perspective) and its run is
mirrored onto the LaneBoard as a Lane (``metadata.source = "subagent"``)
with lifecycle events recorded through ``EventRecorder``.

Security model (defense in depth):
- The sub-agent's tool registry is a hard READ-ONLY whitelist:
  file reading/listing, grep/glob/symbol 检索（工作区边界强制）,
  web_search, web_fetch, memory_search and the browser channel.
  No terminal / write / edit / repl / office — ever. The whitelist is
  enforced structurally (the tools simply are not registered), and the
  sub-agent's own ToolPolicy enforcer still applies on top.
- Capability classification: ``backend/tools/permissions.py`` (the
  ``TOOL_CAPABILITIES`` table) does not exist on main — it arrives with the
  M1 branch. When M1 merges, classify ``agent`` as READ-equivalent (the
  sub-agent whitelist is read-only).

Timeouts and residual risk:
- ``execute`` bounds its wait on the sub-run with ``SUBAGENT_TIMEOUT_S``
  (default 300s; env ``SAGE_AGENT_TOOL_TIMEOUT`` overrides). On timeout the
  tool returns a failure ToolResult and the lane is marked FAILED; the
  primary ReAct loop continues.
- The sub-run executes on a worker thread that CANNOT be killed once
  started: after a timeout the abandoned worker runs on until its own
  iteration cap (``OrchSettings.max_subagent_iterations``, default 6 —
  falls back to ``SUBAGENT_MAX_ITERATIONS``) and then drains in the
  background.
  Mitigation: the sub-agent's ``LLMClient`` enforces a per-request httpx
  timeout (``LLMConfig.timeout``, default 60s — see
  ``backend/core/legacy/llm_client.py``), so a hung LLM call cannot wedge a
  single iteration indefinitely; worst case the leaked thread consumes up to
  6 × 60s of LLM time plus read-only tool time, then exits. If a caller
  injects a custom LLM client that lacks per-request timeouts, that client's
  behavior is the remaining exposure. No additional global kill mechanism is
  provided by design.
- Event-loop: ``SageAgent.run_loop`` dispatches this tool through
  ``loop.run_in_executor`` (see ``backend/core/legacy/agent.py``), so the
  blocking ``future.result()`` wait happens on a pool thread and never
  stalls the asyncio loop (health endpoint, board polling, other sessions).
  ``AgentTool.execute`` does not read the ``ToolExecutionContext``
  ContextVar — it builds all of its state itself — so the context copy
  semantics of ``run_in_executor`` are irrelevant for this tool.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import os
import shutil
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.domain.network_policy import NetworkPolicy
from backend.domain.tool_policy import BACKGROUND_DENY, DEFAULT_MAX_TOOL_CALLS_PER_RUN, ToolPolicy
from backend.orchestration.depth import (
    current_subagent_depth,
    is_nesting_allowed,
    max_nested_subagent_depth,
)
from backend.orchestration.events import EventProvenance, EventRecorder, LaneEvent
from backend.orchestration.lane_registry import LaneRegistry
from backend.orchestration.llm_factory import build_llm_client_from_settings
from backend.orchestration.models import Task
from backend.orchestration.orch_settings import load_orch_settings, resolve_tool_call_budget
from backend.orchestration.subagent_events import SubagentEventSink
from backend.orchestration.subagent_settlement import (
    settlement_stop_reason,
    wrap_subagent_result,
)
from backend.orchestration.task_registry import TaskRegistry
from backend.tools.base import BaseTool, ToolResult, ToolSchema
from backend.tools.bash_tool import BashOutputTool, BashTool
from backend.tools.browser_tool import (
    BrowserCloseTool,
    BrowserCookiesTool,
    BrowserDownloadsTool,
    BrowserInteractTool,
    BrowserLaunchTool,
    BrowserNavigateTool,
    BrowserScreenshotTool,
    BrowserSnapshotTool,
)
from backend.tools.download_tool import HttpDownloadTool
from backend.tools.edit_tool import EditTool
from backend.tools.file_tool import ListDirTool, ReadFileTool, WriteFileTool
from backend.tools.memory_tool import MemorySearchTool
from backend.tools.network_config import load_network_policy
from backend.tools.patch_tool import ApplyPatchTool
from backend.tools.registry import ToolRegistry
from backend.tools.search_tools import GlobSearchTool, GrepSearchTool
from backend.tools.subagent_roles import (
    EXPLORE_SYSTEM_PROMPT,
    SubagentRole,
    resolve_subagent_role,
    role_max_iterations,
    role_system_prompt,
    schema_role_options,
)
from backend.tools.symbol_search_tool import SymbolSearchTool
from backend.tools.web_tool import WebFetchTool, WebSearchTool

logger = logging.getLogger(__name__)

# Delegation whitelist for sub-agents (Round 6 B2: 浏览器通道已并入——
# launch/snapshot/interact/cookies/close 为本地或受审批操作，navigate 为
# EXTERNAL 逐次审批且受网络模式门禁)。2026-11-17 (M1 收尾): 补
# browser_screenshot / browser_downloads（均为 READ，截图取证 + 等下载落盘）；
# 不给 browser_tabs —— 多标签属主对话/researcher 的统筹职责，最小权限。
# P2-J (2026-12-13): 侦察工具面 —— grep/glob（强制工作区边界）/symbol
# （以 workspace 为根）均为 READ 级，与主 agent 口径一致。
# 实际注册边界见 build_readonly_tool_registry（未注册即不可见）。
SUBAGENT_TOOL_WHITELIST: Tuple[str, ...] = (
    "read_file",
    "list_dir",
    "grep_search",
    "glob_search",
    "symbol_search",
    "web_search",
    "web_fetch",
    "http_download",
    "memory_search",
    "browser_launch",
    "browser_navigate",
    "browser_snapshot",
    "browser_interact",
    "browser_screenshot",
    "browser_downloads",
    "browser_cookies",
    "browser_close",
)

# Sub-agents are focused: small iteration budget, capped answers.
# ``SUBAGENT_MAX_ITERATIONS`` is the fallback when orch settings are
# unreadable; the effective budget comes from
# ``OrchSettings.max_subagent_iterations`` (same default).
SUBAGENT_MAX_ITERATIONS = 10  # 与 OrchSettings.max_subagent_iterations 默认对齐 (PR#898)
SUBAGENT_ANSWER_CAP = 20_000


def _resolve_subagent_iterations() -> int:
    """Effective sub-agent iteration budget (settings → constant fallback).

    Settings live in user-controlled JSON, so a malformed value or a broken
    settings backend must never break delegation: any failure — and any
    non-positive value — falls back to ``SUBAGENT_MAX_ITERATIONS``.
    """
    try:
        value = load_orch_settings().max_subagent_iterations
    except Exception:  # noqa: BLE001 — 配置读失败回落常量，绝不抛穿
        logger.warning(
            "load_orch_settings failed; falling back to SUBAGENT_MAX_ITERATIONS=%d",
            SUBAGENT_MAX_ITERATIONS,
            exc_info=True,
        )
        return SUBAGENT_MAX_ITERATIONS
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        return SUBAGENT_MAX_ITERATIONS
    return value


def _resolve_timeout() -> float:
    """Resolve the sub-run wait bound (env ``SAGE_AGENT_TOOL_TIMEOUT``)."""
    raw = os.environ.get("SAGE_AGENT_TOOL_TIMEOUT")
    if raw:
        try:
            value = float(raw)
            if value > 0:
                return value
        except ValueError:
            pass
        logger.warning(
            "Invalid SAGE_AGENT_TOOL_TIMEOUT=%r; falling back to 300s", raw
        )
    return 300.0


# Max time execute() waits on the sub-run before failing the tool call.
# Residual risk (worker thread cannot be killed) documented in the module
# docstring. Overridable via env for tests/ops.
SUBAGENT_TIMEOUT_S: float = _resolve_timeout()

#: 默认（explore）子代理提示词 —— 文本定义在 subagent_roles，保留本名字供
#: 既有导入方使用。
SUBAGENT_SYSTEM_PROMPT = EXPLORE_SYSTEM_PROMPT

#: 超时部分进展里最多保留的最近工具名条数（2026-12-25 M3.2）
_TRACE_TOOLS_CAP = 10


def _format_partial_trace(trace: Optional[Dict[str, Any]]) -> str:
    """把子代理中断时的进展摘要渲染成一行（空进展返回空串）。"""
    if not isinstance(trace, dict):
        return ""
    parts: List[str] = []
    iterations = trace.get("iterations")
    if isinstance(iterations, int) and iterations > 0:
        parts.append(f"已执行 {iterations} 步")
    tools = trace.get("tools")
    if isinstance(tools, list) and tools:
        shown = "、".join(str(t) for t in tools[-5:])
        parts.append(f"最近工具：{shown}")
    last_error = trace.get("last_error")
    if isinstance(last_error, str) and last_error.strip():
        parts.append(f"最后错误：{last_error.strip()[:160]}")
    return "；".join(parts)


def _record_subagent_trace(
    trace: Optional[Dict[str, Any]], event: Any, state_value: Any
) -> None:
    """M3.2: 从 run_loop 事件里记录迭代数/最近工具/最后错误（失败静默）。"""
    if trace is None:
        return
    try:
        iteration = getattr(event, "iteration", None)
        if isinstance(iteration, int) and iteration + 1 > int(
            trace.get("iterations") or 0
        ):
            trace["iterations"] = iteration + 1
        tool_call = getattr(event, "tool_call", None)
        if state_value == "acting" and tool_call is not None:
            name = getattr(tool_call, "name", None)
            if not name and isinstance(tool_call, dict):
                name = tool_call.get("name")
            if name:
                tools = trace.setdefault("tools", [])
                tools.append(str(name))
                if len(tools) > _TRACE_TOOLS_CAP:
                    del tools[: len(tools) - _TRACE_TOOLS_CAP]
        tool_result = getattr(event, "tool_result", None)
        if state_value == "observing" and tool_result is not None:
            is_error = getattr(tool_result, "is_error", None)
            if is_error is None and isinstance(tool_result, dict):
                is_error = tool_result.get("is_error")
            if is_error:
                content = getattr(tool_result, "content", None)
                if content is None and isinstance(tool_result, dict):
                    content = tool_result.get("content")
                trace["last_error"] = str(content or "")[:200]
    except Exception as exc:  # noqa: BLE001 — 遥测失败绝不影响子代理执行
        logger.debug("subagent trace record skipped: %s", exc)


def _new_subagent_workspace() -> Path:
    """Create an owned, private scratch directory for one sub-agent."""
    return Path(tempfile.mkdtemp(prefix="sage-subagent-", dir=tempfile.gettempdir()))


def _cleanup_subagent_workspace(root: Optional[Path]) -> None:
    if root is None:
        return
    try:
        shutil.rmtree(root)
    except FileNotFoundError:
        return
    except OSError:
        logger.warning("Failed to clean sub-agent workspace %s", root, exc_info=True)


def _subagent_policy(policy: Optional[ToolPolicy]) -> Tuple[ToolPolicy, Optional[Path]]:
    parent = policy or ToolPolicy()
    owned_root = None if parent.workspace_root else _new_subagent_workspace()
    root = parent.workspace_root or str(owned_root)
    # 当 parent 是默认 ToolPolicy（未由上游显式注入预算），
    # ``max_tool_calls_per_run`` 恒为默认值 —— 即使 UI 设到 200 子 agent 仍卡默认值次。
    # 经 ``resolve_tool_call_budget`` 实时解析 env > UI 设置 > 默认。
    if policy is None or parent.max_tool_calls_per_run == DEFAULT_MAX_TOOL_CALLS_PER_RUN:
        resolved_budget = resolve_tool_call_budget(parent.max_tool_calls_per_run)
    else:
        resolved_budget = parent.max_tool_calls_per_run
    return (
        ToolPolicy(
            timeout_seconds=parent.timeout_seconds,
            max_output_bytes=parent.max_output_bytes,
            max_result_items=parent.max_result_items,
            max_read_bytes=parent.max_read_bytes,
            max_tool_calls_per_run=resolved_budget,
            workspace_root=root,
            subagent_only=True,
        ),
        owned_root,
    )


def build_readonly_tool_registry(
    policy: Optional[ToolPolicy] = None,
    network_policy: Optional[NetworkPolicy] = None,
) -> ToolRegistry:
    """Build the restricted read-only registry given to sub-agents.

    ``network_policy`` 缺省从 settings 读；出网工具按模式门禁 —— 子代理路径
    不过门禁的话，agent 工具就成了绕过网络模式的后门。
    """
    policy, owned_root = _subagent_policy(policy)
    network_policy = network_policy if network_policy is not None else load_network_policy()
    registry = ToolRegistry()
    registry.register(ReadFileTool(policy=policy, enforce_workspace=True))
    registry.register(ListDirTool(policy=policy, enforce_workspace=True))
    # P2-J：侦察工具面补齐 —— grep/glob 强制工作区边界（显式 path 不得
    # 逃逸 workspace_root），symbol 以 policy.workspace_root 为根（无 path
    # 参数）。三者均 READ 级，与主 agent 已暴露的口径一致。
    registry.register(GrepSearchTool(policy=policy, enforce_workspace=True))
    registry.register(GlobSearchTool(policy=policy, enforce_workspace=True))
    registry.register(SymbolSearchTool(policy=policy))
    if network_policy.search_enabled():
        registry.register(WebSearchTool(policy=policy))
    if network_policy.fetch_enabled():
        registry.register(WebFetchTool(policy=policy, network_policy=network_policy))
        registry.register(HttpDownloadTool(policy=policy, network_policy=network_policy))
    # Round 6 B2: 浏览器通道——navigate(EXTERNAL) 与 web_fetch 同口径受
    # fetch_enabled 门禁（OFFLINE 不暴露出网导航）；launch/snapshot/interact/
    # screenshot/downloads/cookies/close 为本地或受审批操作，无条件注册。
    # 风险审批与网络模式门禁照常生效。2026-11-17 (M1 收尾): 补 screenshot /
    # downloads（均 READ）；tabs 不下放子代理（多标签归主对话/researcher）。
    if network_policy.fetch_enabled():
        registry.register(BrowserNavigateTool(policy=policy))
    registry.register(BrowserLaunchTool(policy=policy))
    registry.register(BrowserSnapshotTool(policy=policy))
    registry.register(BrowserInteractTool(policy=policy))
    registry.register(BrowserScreenshotTool(policy=policy))
    registry.register(BrowserDownloadsTool(policy=policy))
    registry.register(BrowserCookiesTool(policy=policy))
    registry.register(BrowserCloseTool(policy=policy))
    registry.register(MemorySearchTool(policy=policy))
    registry._owned_workspace_root = owned_root  # noqa: SLF001 — lifecycle metadata
    registry._resolved_policy = policy  # noqa: SLF001 — M3.1 角色工具集复用同一隔离策略
    return registry


class AgentTool(BaseTool):
    """
    ``agent`` tool: spawn a focused read-only sub-agent.

    Params:
        description: Short label for the delegation (used on the LaneBoard).
        prompt: The task instruction for the sub-agent.
        subagent_type: Reserved, currently ignored.
    """

    def __init__(
        self,
        policy: Optional[ToolPolicy] = None,
        llm_client: Any = None,
        subagent_factory: Any = None,
        main_agent_resolver: Any = None,
    ) -> None:
        """
        Args:
            policy: ToolPolicy forwarded to the sub-agent's whitelisted tools.
            llm_client: Injectable LLM client for the sub-agent (tests). When
                None, a client is built from the user's endpoint settings at
                execute time; with no settings the tool fails cleanly.
            subagent_factory: Injectable callable ``(tool_registry) -> agent``
                exposing ``async run_loop(messages, max_iterations)`` yielding
                AgentEvents (tests). Defaults to a restricted ``SageAgent``.
            main_agent_resolver: M2: ``(stream_id) -> main agent`` resolver used
                by background mode to deliver completion notes. Defaults to the
                active chat stream registry (lazy import).
        """
        super().__init__(policy=policy)
        self._injected_llm_client = llm_client
        self._subagent_factory = subagent_factory
        self._main_agent_resolver = main_agent_resolver

    def _build_schema(self) -> ToolSchema:
        try:
            role_ids, role_desc = schema_role_options()
        except Exception:  # noqa: BLE001 — DB 不可用时降级内置三角色
            role_ids = ["explore", "plan", "general-purpose"]
            role_desc = "可选子代理角色（缺省 explore）：explore / plan / general-purpose"
        return ToolSchema(
            name="agent",
            description=(
                "Launch a focused sub-agent to handle a delegated task. The default "
                "'explore' role has read-only tools (file/directory reading, web "
                "search/fetch, memory search) and a controlled browser channel; "
                "'general-purpose' may also modify files and run commands (subject "
                "to the same policy/approval gates). Returns a final answer. Use it "
                "to parallelize investigation work without polluting the main context."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "description": {
                        "type": "string",
                        "description": "A short (3-5 word) label for the delegated task",
                    },
                    "prompt": {
                        "type": "string",
                        "description": "The full task instruction for the sub-agent",
                    },
                    "subagent_type": {
                        "type": "string",
                        "enum": role_ids,
                        "description": role_desc,
                    },
                    "background": {
                        "type": "boolean",
                        "description": (
                            "Run the sub-agent in the background and return immediately. "
                            "When it finishes, a 【后台子代理完成】 note is injected into "
                            "your context at the next iteration boundary. Use for work "
                            "that can proceed while you keep working."
                        ),
                    },
                },
                "required": ["description", "prompt"],
            },
        )

    def execute(
        self,
        description: str = "",
        prompt: str = "",
        subagent_type: Optional[str] = None,
        **kwargs: Any,  # forward-compat: tolerate extra LLM-provided params
    ) -> ToolResult:
        """Run the sub-agent synchronously (worker thread) and mirror to a lane."""
        description = (description or "").strip()
        prompt = (prompt or "").strip()
        if not description or not prompt:
            return ToolResult(
                success=False,
                error="agent tool requires non-empty 'description' and 'prompt'",
            )
        role, known = resolve_subagent_role(subagent_type)
        if not known:
            return ToolResult(
                success=False,
                error=(
                    f"unknown_subagent_type: {subagent_type!r}。"
                    "可用角色见工具 schema 的 subagent_type 枚举"
                ),
            )

        llm_client = self._injected_llm_client
        if llm_client is None:
            llm_client = build_llm_client_from_settings()
        if llm_client is None:
            return ToolResult(
                success=False,
                error="no_llm_configured: sub-agent requires a configured LLM endpoint",
            )

        # Create the lane up-front so the board shows the live sub-agent run.
        task_registry = TaskRegistry()
        lane_registry = LaneRegistry()
        event_recorder = EventRecorder()

        task = Task(
            task_id=f"task-{uuid.uuid4().hex[:12]}",
            name=f"subagent: {description[:80]}",
            description=prompt[:500],
            task_type="research",
            parameters={"source": "subagent"},
        )
        task_registry.create_task(task)
        lane = lane_registry.create_lane(
            task.task_id,
            metadata={"source": "subagent", "description": description[:200]},
        )
        lane_registry.bind_agent(lane.lane_id, "subagent")
        event_recorder.record(
            LaneEvent.STARTED,
            lane_id=lane.lane_id,
            task_id=task.task_id,
            agent_id="subagent",
            provenance=EventProvenance.LIVE_LANE,
            metadata={"source": "subagent"},
        )
        # CREATED -> READY -> RUNNING so the board shows the live run.
        lane_registry.mark_ready(lane.lane_id)
        lane_registry.mark_running(lane.lane_id)
        # 2026-12-25 M3.1: task 也要 CREATED→RUNNING。此前从未调用 mark_running
        # → 成功/失败路径的 mark_failed/mark_completed 因状态校验抛 ValueError
        # 被 registry 吞掉，orch_plan_tasks 留在 created 的孤儿行。
        task_registry.mark_running(task.task_id)

        try:
            answer, error = self._run_subagent_sync(
                llm_client, description, prompt, role=role
            )
        except concurrent.futures.TimeoutError:
            # Wait bound exceeded — the worker thread is abandoned (it drains
            # in the background; see module docstring residual-risk note). The
            # lane fails with a "timeout" reason and the primary loop goes on.
            logger.warning(
                "Sub-agent timed out after %.1fs (lane will be FAILED)",
                SUBAGENT_TIMEOUT_S,
            )
            error = (
                f"timeout: 子代理执行超时（{SUBAGENT_TIMEOUT_S:g} 秒），"
                "已放弃等待，后台线程将自行结束"
            )
            answer = ""
        except Exception as exc:  # sub-agent crashed — lane fails, loop continues
            logger.exception("Sub-agent execution crashed: %s", exc)
            error = str(exc)
            answer = ""

        if error is not None:
            lane_registry.mark_failed(lane.lane_id, error=error)
            event_recorder.record(
                LaneEvent.FAILED,
                lane_id=lane.lane_id,
                task_id=task.task_id,
                agent_id="subagent",
                provenance=EventProvenance.LIVE_LANE,
                metadata={"error": error[:500]},
            )
            task_registry.mark_failed(task.task_id, error=error)
            return ToolResult(
                success=False,
                error=f"subagent_failed: {error}",
                content={
                    "lane_id": lane.lane_id,
                    "stop_reason": settlement_stop_reason(error),
                    "answer_chars": 0,
                },
            )

        lane_registry.mark_succeeded(lane.lane_id)
        event_recorder.record(
            LaneEvent.SUCCEEDED,
            lane_id=lane.lane_id,
            task_id=task.task_id,
            agent_id="subagent",
            provenance=EventProvenance.LIVE_LANE,
            metadata={"answer_chars": len(answer)},
        )
        task_registry.mark_completed(task.task_id, result={"answer_chars": len(answer)})

        truncated = len(answer) > SUBAGENT_ANSWER_CAP
        return ToolResult(
            success=True,
            content={
                "answer": wrap_subagent_result(answer[:SUBAGENT_ANSWER_CAP]),
                "answer_chars": min(len(answer), SUBAGENT_ANSWER_CAP),
                "lane_id": lane.lane_id,
                "stop_reason": "done",
                "truncated": truncated,
            },
        )

    async def execute_async(  # noqa: PLR0911 — 角色/后台/深度/LLM/超时多出口语义清晰
        self,
        description: str = "",
        prompt: str = "",
        subagent_type: Optional[str] = None,  # reserved for future specialization
        _tool_call_id: Optional[str] = None,  # run_loop 注入的 conductor 工具调用 ID
        background: bool = False,
        **kwargs: Any,  # forward-compat: tolerate extra LLM-provided params
    ) -> ToolResult:
        """异步执行子代理 —— 原生协程,落在事件循环上（live-events P2）。

        与同步 ``execute``（worker 线程 + ``asyncio.run``）等价,但:

        - **L12 根修**: ``asyncio.wait_for`` 超时即取消内层协程 —— 子
          run_loop 的 ``async for`` 在取消点收口,LLM 请求/工具等待被真正
          中断,不再遗弃后台线程空跑 6×60s。
        - **事件转发**: 经 ``agent_event_bridge`` 把子 run_loop 中间事件
          投影为聊天流 ``subagent_event`` 镜像（仅异步通路 —— 跨线程不能
          直接 ``put_nowait``）;结束时补发合成 ``task_status`` 让前端
          轻量任务板收敛到终态。

        run_loop 的 ``agent`` 分发点优先调用本方法;仅旧调用方/测试桩
        （只实现 ``execute``）回落 ``run_in_executor``。
        """
        description = (description or "").strip()
        prompt = (prompt or "").strip()
        if not description or not prompt:
            return ToolResult(
                success=False,
                error="agent tool requires non-empty 'description' and 'prompt'",
            )

        # M3.1: subagent_type 角色解析（空值 = explore，行为与历史一致）。
        role, known = resolve_subagent_role(subagent_type)
        if not known:
            return ToolResult(
                success=False,
                error=(
                    f"unknown_subagent_type: {subagent_type!r}。"
                    "可用角色见工具 schema 的 subagent_type 枚举"
                ),
            )

        # M2: 后台模式 —— 立即返回句柄；子代理完成后经主 agent 的系统通知
        # 队列在下一迭代边界回传结果（不阻塞主循环）。实现见 agent_background。
        # TEC M3.2: 续跑派发收窄 —— 当 policy.background_mode == "deny"，拒绝后台派发。
        if background and self._policy.background_mode == BACKGROUND_DENY:
            return ToolResult(
                success=False,
                error=(
                    "background_dispatch_denied: 当前调度策略禁止后台派发"
                    "（TEC M3.2 续跑防自派生）。子代理无法以 background=true 启动"
                ),
            )
        if background:
            from backend.tools.agent_background import start_background

            return await start_background(
                tool=self,
                resolver=self._main_agent_resolver,
                description=description,
                prompt=prompt,
                subagent_type=subagent_type,
            )

        # O5 (2026-09-08): 嵌套深度守卫 —— 编排子代理（depth ≥ 1）不允许
        # 经本工具再生孙代理。此前仅靠 profile 白名单结构性拦截（种子角色
        # 均不含 agent），自定义 profile 加白即可穿透且无深度限制。
        # 限制：同步 execute 遗弃线程通路不复制 contextvars，不设防（生产
        # run_loop 对 agent 工具优先走本异步通路）。
        if not is_nesting_allowed():
            return ToolResult(
                success=False,
                error=(
                    "subagent_depth_exceeded: 当前已处于子代理上下文"
                    f"（深度 {current_subagent_depth()}），不允许再派生子代理"
                    f"（上限 {max_nested_subagent_depth()}）"
                ),
            )

        # P2-R: 全局子代理容量治理 —— 单 run 总数上限 + 全局并发席位
        # （与 ChatDispatcher / API lane / 后台通路共享同一容量池）。
        from backend.orchestration.subagent_capacity import (
            get_subagent_governor,
            resolve_max_total_per_run,
        )

        try:
            from backend.tools.context import current_tool_context

            _ctx = current_tool_context()
        except Exception:  # noqa: BLE001 — 上下文缺失不阻塞执行
            _ctx = None
        _run_key = ""
        if _ctx is not None:
            _run_key = (
                getattr(_ctx, "stream_id", None)
                or getattr(_ctx, "session_id", None)
                or ""
            )
        _governor = get_subagent_governor()
        if _run_key:
            _cap_limit = resolve_max_total_per_run()
            _cap_ok, _cap_used = _governor.try_reserve_total(
                _run_key, limit=_cap_limit
            )
            if not _cap_ok:
                return ToolResult(
                    success=False,
                    error=(
                        f"subagent_limit_per_run: 本 run 子代理总数上限"
                        f"（{_cap_limit}）已达（{_cap_used}），拒绝派生子代理"
                    ),
                )

        llm_client = self._injected_llm_client
        if llm_client is None:
            llm_client = build_llm_client_from_settings()
        if llm_client is None:
            return ToolResult(
                success=False,
                error="no_llm_configured: sub-agent requires a configured LLM endpoint",
            )

        # 事件桥: producer 在流开始时按 session 登记;子代理事件经它进聊天流。
        # 无桥（非流上下文/测试）→ emitter=None,行为退化为纯执行。
        from backend.tools.agent_event_bridge import get_stream_emitter

        session_id = _ctx.session_id if _ctx is not None else None
        emitter = get_stream_emitter(session_id)

        task_registry = TaskRegistry()
        lane_registry = LaneRegistry()
        event_recorder = EventRecorder()

        task = Task(
            task_id=f"task-{uuid.uuid4().hex[:12]}",
            name=f"subagent: {description[:80]}",
            description=prompt[:500],
            task_type="research",
            parameters={"source": "subagent"},
        )
        task_registry.create_task(task)
        lane = lane_registry.create_lane(
            task.task_id,
            metadata={"source": "subagent", "description": description[:200]},
        )
        lane_registry.bind_agent(lane.lane_id, "subagent")
        event_recorder.record(
            LaneEvent.STARTED,
            lane_id=lane.lane_id,
            task_id=task.task_id,
            agent_id="subagent",
            provenance=EventProvenance.LIVE_LANE,
            metadata={"source": "subagent"},
        )
        lane_registry.mark_ready(lane.lane_id)
        lane_registry.mark_running(lane.lane_id)
        # 2026-12-25 M3.1: task 也 CREATED→RUNNING（同同步通路：修孤儿行）。
        task_registry.mark_running(task.task_id)

        # 2026-12-25 M3.2: 超时部分进展 —— 事件循环里记录最近工具/迭代/错误，
        # 超时取消时随错误文案与 content.partial 返回，避免「300s 超时零结果」。
        trace: Dict[str, Any] = {"iterations": 0, "tools": [], "last_error": None}

        # 前端轻量任务板的 run/task 键（与编排 run 空间隔离）
        mirror_run_id = f"agent-{task.task_id}"
        sink: Optional[SubagentEventSink] = None
        if emitter is not None:
            def _emit_chat(event: Dict[str, Any]) -> None:
                if event:
                    emitter(event)

            sink = SubagentEventSink(
                run_id=mirror_run_id,
                task_id="a1",
                entity_task_id="a1",
                agent_id="subagent",
                goal=description,
                parent_tool_call_id=_tool_call_id,
                emit_chat=_emit_chat,
                publish_event=None,  # 合成 run 不入 canonical/快照,防污染编排历史
            )

        def _finalize_run(ans: str, err: Optional[str]) -> None:
            """lane/task/合成事件终态收尾（正常路径与超时转后台回调共用，M9）。"""
            if err is not None:
                lane_registry.mark_failed(lane.lane_id, error=err)
                event_recorder.record(
                    LaneEvent.FAILED,
                    lane_id=lane.lane_id,
                    task_id=task.task_id,
                    agent_id="subagent",
                    provenance=EventProvenance.LIVE_LANE,
                    metadata={"error": err[:500]},
                )
                task_registry.mark_failed(task.task_id, error=err)
                if emitter is not None:
                    emitter({
                        "state": "task_status",
                        "run_id": mirror_run_id,
                        "task_id": "a1",
                        "status": "failed",
                        "agent_id": "subagent",
                        "goal": description,
                        "error": err[:500],
                        "retry_count": 0,
                        "output_preview": None,
                        "parent_tool_call_id": _tool_call_id,
                    })
                return
            lane_registry.mark_succeeded(lane.lane_id)
            event_recorder.record(
                LaneEvent.SUCCEEDED,
                lane_id=lane.lane_id,
                task_id=task.task_id,
                agent_id="subagent",
                provenance=EventProvenance.LIVE_LANE,
                metadata={"answer_chars": len(ans)},
            )
            task_registry.mark_completed(
                task.task_id, result={"answer_chars": len(ans)}
            )
            if emitter is not None:
                emitter({
                    "state": "task_status",
                    "run_id": mirror_run_id,
                    "task_id": "a1",
                    "status": "done",
                    "agent_id": "subagent",
                    "goal": description,
                    "error": None,
                    "retry_count": 0,
                    "output_preview": ans[:500],
                    "parent_tool_call_id": _tool_call_id,
                })

        try:
            # O3: session_id 仅在非空且内层方法接受时透传 —— 集成测试常以
            # 窄签名桩整体替换 _run_subagent_async，探测后透传兼容两者。
            from backend.orchestration.subagent_runner import func_accepts_kwarg

            inner_kwargs: Dict[str, Any] = {"event_sink": sink}
            if session_id and func_accepts_kwarg(
                self._run_subagent_async, "session_id"
            ):
                inner_kwargs["session_id"] = session_id
            if func_accepts_kwarg(self._run_subagent_async, "role"):
                inner_kwargs["role"] = role
<<<<<<< HEAD
            async with _governor.seat(_run_key):
                answer, error = await asyncio.wait_for(
                    self._run_subagent_async(
                        llm_client, description, prompt, **inner_kwargs
                    ),
                    timeout=SUBAGENT_TIMEOUT_S,
                )
        except (TimeoutError, asyncio.TimeoutError):  # noqa: UP041 — py3.8/3.10: asyncio.TimeoutError 不等于 builtin TimeoutError; 3.11+ 同一类
            # wait_for 已取消内层协程 —— 子 run_loop 在取消点收口,
=======
            if func_accepts_kwarg(self._run_subagent_async, "trace"):
                inner_kwargs["trace"] = trace
            async with _governor.seat(_run_key):
                # 2026-12-25 第二轮 M9: wait_for → ensure_future + wait(timeout)。
                # 超时不再无条件取消 —— 有活跃流时可转入后台继续跑（不丢已做工作）；
                # 无流/配额满等不可转入场景回退「取消 + 失败」（历史行为）。
                sub_task = asyncio.ensure_future(
                    self._run_subagent_async(
                        llm_client, description, prompt, **inner_kwargs
                    )
                )
                try:
                    _done, _pending = await asyncio.wait(
                        {sub_task}, timeout=SUBAGENT_TIMEOUT_S
                    )
                except asyncio.CancelledError:
                    if not sub_task.done():
                        sub_task.cancel()
                    raise
                if _done:
                    answer, error = sub_task.result()
                else:
                    from backend.tools.agent_background import adopt_timed_out_task

                    adopted = adopt_timed_out_task(
                        task=sub_task,
                        resolver=self._main_agent_resolver,
                        description=description,
                        finalize=_finalize_run,
                        trace=trace,
                    )
                    if adopted is None:
                        sub_task.cancel()
                        try:
                            await sub_task  # 等协程在取消点收口（保证 cancelled 状态落地）
                        except asyncio.CancelledError:
                            pass
                        except Exception as sub_exc:  # noqa: BLE001 — 超时收口吞子代理自身异常
                            logger.debug("超时收口时子代理异常: %s", sub_exc)
                        raise TimeoutError()
                    adopted_handle = str(adopted.get("handle_id") or "")
                    logger.info(
                        "Sub-agent exceeded %.1fs sync window; adopted to background handle=%s",
                        SUBAGENT_TIMEOUT_S,
                        adopted_handle,
                    )
                    _partial_note = _format_partial_trace(trace)
                    return ToolResult(
                        success=True,
                        content={
                            "status": "running",
                            "adopted_from_timeout": True,
                            "handle_id": adopted_handle,
                            "lane_id": lane.lane_id,
                            "partial": trace,
                            "message": (
                                f"子代理超过同步等待窗（{SUBAGENT_TIMEOUT_S:g} 秒）已"
                                "转入后台继续运行（未取消）"
                                + (f"（{_partial_note}）" if _partial_note else "")
                                + "；完成后会以【后台子代理完成】通知你，期间可继续其他"
                                "工作，不要重复派发同一任务。"
                            ),
                        },
                    )
        except TIMEOUT_ERRORS:  # py38: asyncio.TimeoutError（与本型不同类）
            # 不可转入后台的超时：子协程已在上面 cancel —— 在取消点收口,
>>>>>>> origin/main
            # 不存在遗弃线程（异步通路的 L12 根修）。
            logger.warning(
                "Sub-agent timed out after %.1fs (coroutine cancelled, lane FAILED)",
                SUBAGENT_TIMEOUT_S,
            )
            partial_note = _format_partial_trace(trace)
            error = (
                f"timeout: 子代理执行超时（{SUBAGENT_TIMEOUT_S:g} 秒），已取消"
                + (f"（{partial_note}）" if partial_note else "")
                + "。可缩小任务范围后重试，或用 background=true 改为后台执行"
            )
            answer = ""
        except Exception as exc:  # noqa: BLE001 — 子代理崩溃,lane 失败,主循环继续
            logger.exception("Sub-agent execution crashed: %s", exc)
            error = str(exc)
            answer = ""

        _finalize_run(answer, error)
        if error is not None:
            return ToolResult(
                success=False,
                error=f"subagent_failed: {error}",
                content={
                    "lane_id": lane.lane_id,
                    "stop_reason": settlement_stop_reason(error),
                    "answer_chars": 0,
<<<<<<< HEAD
=======
                    "partial": trace,
>>>>>>> origin/main
                },
            )

        truncated = len(answer) > SUBAGENT_ANSWER_CAP
        return ToolResult(
            success=True,
            content={
                "answer": wrap_subagent_result(answer[:SUBAGENT_ANSWER_CAP]),
                "answer_chars": min(len(answer), SUBAGENT_ANSWER_CAP),
                "lane_id": lane.lane_id,
                "stop_reason": "done",
                "truncated": truncated,
            },
        )

    # ------------------------------------------------------------------
    # Sub-agent execution
    # ------------------------------------------------------------------

    def _run_subagent_sync(
        self,
        llm_client: Any,
        description: str,
        prompt: str,
        role: Optional[SubagentRole] = None,
    ) -> Tuple[str, Optional[str]]:
        """Run the async sub-agent loop on a worker thread (sync façade).

        Raises:
            concurrent.futures.TimeoutError: when the sub-run exceeds
                ``SUBAGENT_TIMEOUT_S``. The worker is abandoned (cannot be
                killed) and drains in the background.
        """
        # Deliberately NOT a context manager: ``__exit__`` calls
        # ``shutdown(wait=True)``, which on timeout would block the caller
        # until the hung worker finishes — defeating SUBAGENT_TIMEOUT_S.
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sage-subagent")
        try:
            # M3.1: role 仅在非 None 且内层方法接受时透传 —— 兼容窄签名测试桩。
            from backend.orchestration.subagent_runner import func_accepts_kwarg

            inner_kwargs: Dict[str, Any] = {}
            if role is not None and func_accepts_kwarg(
                self._run_subagent_async, "role"
            ):
                inner_kwargs["role"] = role
            future = pool.submit(
                asyncio.run,
                self._run_subagent_async(
                    llm_client, description, prompt, **inner_kwargs
                ),
            )
            return future.result(timeout=SUBAGENT_TIMEOUT_S)
        finally:
            # wait=False: an abandoned worker keeps running on its own thread
            # and exits once the sub-loop hits its iteration cap.
            pool.shutdown(wait=False)

    async def _run_subagent_async(
        self,
        llm_client: Any,
        description: str,
        prompt: str,
        event_sink: Optional[SubagentEventSink] = None,
        session_id: Optional[str] = None,
        role: Optional[SubagentRole] = None,
        trace: Optional[Dict[str, Any]] = None,
    ) -> Tuple[str, Optional[str]]:
        """Drive ``run_loop`` to completion; return (answer, error).

        ``event_sink``（live-events P2）非 None 时逐事件投影转发 —— sink
        自身吞错，转发失败绝不杀死子代理执行。

        ``session_id``（O3, 2026-09-08）非空时透传 child.run_loop 做
        usage_events 会话归因 —— 单委派子代理的 LLM 消耗自此计入主会话。

        ``trace``（2026-12-25 M3.2）非 None 时就地记录迭代数/最近工具/最后错误，
        超时被取消后由调用方渲染为「部分进展」。
        """
        subagent = self._build_subagent(role)
        # 2026-12-25 M3.3: 置位子代理嵌套深度 —— 嵌套派生守卫（O5）与出网闸门
        # 「子代理无人值守」判定都依赖它；此前本通路 depth 恒为 0。
        from backend.orchestration.depth import (
            current_subagent_depth,
            enter_subagent_depth,
            exit_subagent_depth,
        )

        _depth_token = enter_subagent_depth(current_subagent_depth() + 1)
        try:
            # Inject the LLM client post-construction so tests can pass mocks and
            # production reuses the settings-derived client without SageAgent
            # building its own.
            subagent.llm_client = llm_client

            system_prompt = (
                role_system_prompt(role) if role is not None else SUBAGENT_SYSTEM_PROMPT
            )
            messages = [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": f"Delegated task ({description}):\n\n{prompt}",
                },
            ]

            answer = ""
            error: Optional[str] = None
            saw_done = False
            # O3: session_id 仅在非空且 run_loop 接受时透传 —— 兼容只接受
            # (messages, max_iterations) 的测试桩。惰性导入探测 helper：
            # subagent_runner 顶层 import SageAgent（反向依赖 backend.tools），
            # 模块顶层导入会成环。
            from backend.orchestration.subagent_runner import (
                run_loop_accepts_dynamic_budget,
                run_loop_accepts_session_id,
            )

            subagent_iterations = (
                role_max_iterations(role)
                if role is not None and role_max_iterations(role) is not None
                else _resolve_subagent_iterations()
            )
            run_kwargs: Dict[str, Any] = {}
            if run_loop_accepts_dynamic_budget(subagent):
                # 2026-11-01: 委派子代理接入动态预算 —— 以
                # max_subagent_iterations 为初始预算，卡死检测 / 自动延长
                # 与主 agent 同源（不再到点直接失败）。
                run_kwargs["dynamic_budget"] = True
                run_kwargs["initial_iteration_budget"] = subagent_iterations
            else:
                run_kwargs["max_iterations"] = subagent_iterations
            if session_id and run_loop_accepts_session_id(subagent):
                run_kwargs["session_id"] = session_id
            async for event in subagent.run_loop(messages, **run_kwargs):
                if event_sink is not None:
                    await event_sink(event)
                state = getattr(event, "state", None)
                state_value = getattr(state, "value", state)
                _record_subagent_trace(trace, event, state_value)
                if state_value == "done":
                    saw_done = True
                    answer = event.content or ""
                elif state_value == "failed":
                    error = event.error or "subagent_loop_failed"

            if error is not None:
                return "", error
            if not saw_done:
                # 上限值随错误码一并下发，前端据此提示用户该调到多少
                return "", f"subagent_exhausted_iterations (limit={subagent_iterations})"
            return answer, None
        finally:
            exit_subagent_depth(_depth_token)
            _cleanup_subagent_workspace(getattr(subagent, "_owned_workspace_root", None))

    def _build_subagent(self, role: Optional[SubagentRole] = None) -> Any:
        """Construct a SageAgent with the role-appropriate tool registry."""
        if role is None:
            from backend.tools.subagent_roles import BUILTIN_ROLES

            role = BUILTIN_ROLES["explore"]
        registry = self._build_role_registry(role)
        if self._subagent_factory is not None:
            try:
                subagent = self._subagent_factory(registry)
            except Exception:
                _cleanup_subagent_workspace(
                    getattr(registry, "_owned_workspace_root", None)
                )
                raise
            subagent._owned_workspace_root = getattr(registry, "_owned_workspace_root", None)
            return subagent

        # Lazy import: backend.core.legacy.agent imports backend.tools — the
        # reverse direction — so importing at module load would cycle.
        from backend.core.legacy.agent import SageAgent

        # bare=True: skip the memory stack and register_all_tools (which
        # cold-starts MCP list_tools) — the full default registry built by a
        # plain SageAgent() would be discarded immediately below. The sub-run
        # only drives run_loop, which needs neither the memory stack nor the
        # default tools.
        agent_kwargs: Dict[str, Any] = {"bare": True}
        # M3.1: DB profile 角色透传 agent_id —— profile 的 max_iterations /
        # 记忆归属等运行时配置随之生效（system prompt 仍由角色决定）。
        if role.kind == "profile" and role.profile:
            agent_kwargs["agent_id"] = role.role_id
        subagent = SageAgent(**agent_kwargs)
        subagent.tool_registry = registry
        subagent._owned_workspace_root = getattr(registry, "_owned_workspace_root", None)
        return subagent

    def _build_role_registry(self, role: SubagentRole) -> ToolRegistry:
        """M3.1: 角色 → 子代理工具注册表。

        - explore / plan：只读白名单（历史行为）；
        - general-purpose：只读 + 写/编辑/补丁/命令（全部受 ToolPolicy、
          工作区隔离与审批门禁约束）；
        - DB profile：从子代理可用全集中按 profile.tools 白名单过滤；
          tools 缺省（None）→ 只读，显式空列表 → 无工具。
        """
        if role.kind in ("explore", "plan"):
            return build_readonly_tool_registry(self._policy)

        full = self._build_full_registry()
        if role.kind == "general":
            return full

        allowed = role.profile.get("tools") if role.profile else None
        if not isinstance(allowed, list):
            _cleanup_subagent_workspace(getattr(full, "_owned_workspace_root", None))
            return build_readonly_tool_registry(self._policy)
        filtered = ToolRegistry()
        names = {str(name) for name in allowed}
        for name in full.list_names():
            if name in names:
                tool = full.get(name)
                if tool is not None:
                    filtered.register(tool)
        filtered._owned_workspace_root = getattr(full, "_owned_workspace_root", None)  # noqa: SLF001
        filtered._resolved_policy = getattr(full, "_resolved_policy", None)  # noqa: SLF001
        return filtered

    def _build_full_registry(self) -> ToolRegistry:
        """只读全集 + 写/编辑/补丁/命令（同一隔离策略与 scratch 根）。"""
        readonly = build_readonly_tool_registry(self._policy)
        policy = getattr(readonly, "_resolved_policy", None) or _subagent_policy(
            self._policy
        )[0]
        registry = ToolRegistry()
        for name in readonly.list_names():
            tool = readonly.get(name)
            if tool is not None:
                registry.register(tool)
        registry.register(WriteFileTool(policy=policy))
        registry.register(EditTool(policy=policy))
        registry.register(ApplyPatchTool(policy=policy))
        registry.register(BashTool(policy=policy))
        registry.register(BashOutputTool(policy=policy))
        registry._owned_workspace_root = getattr(readonly, "_owned_workspace_root", None)  # noqa: SLF001
        registry._resolved_policy = policy  # noqa: SLF001
        return registry
