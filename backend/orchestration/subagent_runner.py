"""``SubagentRunner`` — 编排子任务的真实 agent 执行 runner（Wave 1 P0-1/P0-3）。

把子任务执行从 ChatDispatcher 内联的 ``SageAgent.run_loop`` 提升为
``LaneExecutor.agent_runner`` 契约的 callable，使 RecoveryPolicy 重试
在 lane 执行循环中生效。子 agent 以 ``ToolPolicy(workspace_root=scratch_dir)``
构造（P0-3 隔离）：write_file 被 ``file_tool._path_within_workspace`` 边界检查
锁进 scratch 目录，越界写返回 ``path_outside_workspace`` 拒绝。
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
from typing import Any, Awaitable, Callable, Dict, FrozenSet, Iterable, List, Optional

from backend.agents.profiles import get_enabled_agent
from backend.chat.specialist_binding import PRIMARY_AGENT_ID, resolve_bound_specialist
from backend.chat.specialist_prompt_composer import compose_system_prompt
from backend.core.lazy import load_attr, module_getattr
from backend.core.legacy.agent_state import AgentEvent
from backend.domain.tool_policy import BACKGROUND_ALLOW, ToolPolicy
from backend.orchestration.executor import LaneExecutor
from backend.orchestration.heartbeat import LaneHeartbeatPinger
from backend.orchestration.models import Lane
from backend.orchestration.orch_settings import resolve_tool_call_budget
from backend.orchestration.subagent_messaging import (
    REPORT_DIRECTIVE,
    ensure_report_tool_visible,
)
from backend.orchestration.tdd_guard import TddGuard
from backend.orchestration.workflow_mode import resolve_workflow_mode

# Phase 3 (startup perf): SageAgent / validate_against_schema 惰性解析的源模块
_AGENT_MODULE = "backend.core.legacy.agent"
_VALIDATOR_MODULE = "backend.tools.structured_output_tool"

# 保持 `patch("backend.orchestration.subagent_runner.SageAgent")` 等模块级属性契约。
_LAZY_EXPORTS = {
    "SageAgent": _AGENT_MODULE,
    "validate_against_schema": _VALIDATOR_MODULE,
}


def __getattr__(name: str) -> Any:
    return module_getattr(name, _LAZY_EXPORTS, globals(), __name__)

logger = logging.getLogger(__name__)

#: 历史重放最多保留的非 system 消息数。
MAX_REPLAY_MESSAGES = 20

#: schema 声明时注入 user message 的硬性格式要求前缀。
_SCHEMA_DIRECTIVE = (
    "\n\n输出格式硬性要求：你的最终回复必须只包含一个符合以下 JSON Schema "
    "的 JSON 对象（可放在代码围栏中），不要输出其他文字。\n"
)


def func_accepts_kwarg(func: Any, kwarg: str) -> bool:
    """探测可调用对象是否接受 ``kwarg`` 关键字参数（O3 兼容层）。

    测试桩/旧扩展常以窄签名替换内部方法 —— 透传新 kwarg 前先探测，
    避免 TypeError 杀死执行。
    """
    import inspect

    try:
        sig = inspect.signature(func)
    except (TypeError, ValueError):  # noqa: BLE001 — 内建/ exotic 可调用
        return False
    if kwarg in sig.parameters:
        return True
    return any(
        p.kind == inspect.Parameter.VAR_KEYWORD
        for p in sig.parameters.values()
    )


def run_loop_accepts_session_id(agent: Any) -> bool:
    """探测 agent 的 ``run_loop`` 是否接受 ``session_id`` kwarg（O3）。"""
    return func_accepts_kwarg(agent.run_loop, "session_id")


def run_loop_accepts_dynamic_budget(agent: Any) -> bool:
    """探测 agent 的 ``run_loop`` 是否接受动态预算参数（2026-11-01）。"""
    return func_accepts_kwarg(
        agent.run_loop, "dynamic_budget"
    ) and func_accepts_kwarg(agent.run_loop, "initial_iteration_budget")


def run_lane_accepts_backoff(fn: Any) -> bool:
    """探测（可能被 mock.patch 包装的）``run_lane_with_retry`` 是否接受
    ``backoff_secs`` kwarg（RT10 兼容层）。

    ``mock.patch(target, side_effect=fake)`` 产出的 MagicMock 的
    ``inspect.signature`` 恒为 ``(*args, **kwargs)``——直接探测会误判为
    接受任意 kwarg，真实调用仍会落进三参 ``fake`` 的 TypeError。这里
    穿透到 ``side_effect`` 真实函数探测；``side_effect`` 是返回值列表等
    不可调用对象时按原对象探测（Mock 本身吞任意 kwarg，无害）。
    """
    probe = getattr(fn, "side_effect", None)
    target = probe if callable(probe) else fn
    return func_accepts_kwarg(target, "backoff_secs")


def run_lane_accepts_on_retry(fn: Any) -> bool:
    """探测 ``run_lane_with_retry`` 是否接受 ``on_retry`` kwarg（2026-12-08）。

    与 ``run_lane_accepts_backoff`` 同款穿透逻辑：旧的三参测试桩不得被
    新 kwarg 打爆，只有真实函数或声明了该参数的 fake 才接收重试回调。
    """
    probe = getattr(fn, "side_effect", None)
    target = probe if callable(probe) else fn
    return func_accepts_kwarg(target, "on_retry")


def _resolve_workflow_mode(task: Any) -> str:
    """解析任务的 workflow_mode：packet > parameters > env > 默认 "tdd"。

    优先级：
    1. ``task.packet.workflow_mode``（显式声明）
    2. ``task.parameters["workflow_mode"]``（调用方透传）
    3. 环境变量 ``SAGE_TDD_MODE``（全局兜底）
    4. 默认值 ``"tdd"``
    """
    explicit = None
    packet = getattr(task, "packet", None)
    if packet is not None:
        explicit = getattr(packet, "workflow_mode", None)
    if explicit not in ("tdd", "fast"):
        explicit = task.parameters.get("workflow_mode") if hasattr(task, "parameters") else None
    return resolve_workflow_mode(explicit=explicit)


def _with_upstream_results(user_content: str, task: Any) -> str:
    """C1（2026-12-05）：上游依赖任务结果前置到 user prompt。

    缺省/空键时原样返回（旧 prompt 逐字不变）；非 str 视为未声明。
    """
    upstream = None
    if hasattr(task, "parameters") and isinstance(task.parameters, dict):
        upstream = task.parameters.get("upstream_results")
    if isinstance(upstream, str) and upstream.strip():
        return (
            "【上游任务结果（可直接引用，无需重复执行）】\n"
            f"{upstream.strip()}\n\n" + user_content
        )
    return user_content


def extract_json_payload(text: str) -> Optional[Dict[str, Any]]:
    """从 LLM 输出文本提取 JSON object；三种形态依次尝试，失败返回 None。

    优先级：整段即 JSON > ``` 围栏 > 首个 ``{`` 到末个 ``}`` 子串。
    """
    candidate = (text or "").strip()
    if not candidate:
        return None
    try:
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass
    fence_start = candidate.find("```json")
    if fence_start == -1:
        fence_start = candidate.find("```")
    if fence_start != -1:
        body_start = candidate.find("\n", fence_start)
        fence_end = candidate.find("```", fence_start + 3)
        if body_start != -1 and fence_end > body_start:
            try:
                parsed = json.loads(candidate[body_start + 1 : fence_end].strip())
                return parsed if isinstance(parsed, dict) else None
            except ValueError:
                pass
    brace_start = candidate.find("{")
    brace_end = candidate.rfind("}")
    if brace_start != -1 and brace_end > brace_start:
        try:
            parsed = json.loads(candidate[brace_start : brace_end + 1])
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None
    return None


def build_child_tool_policy(
    policy_root: Optional[str],
    guard: Optional[Any],
    denied_tools: Optional[FrozenSet[str]] = None,
    background_mode: str = BACKGROUND_ALLOW,
    session_workspace: Optional[str] = None,
) -> Optional[ToolPolicy]:
    """构造子 agent 的 ToolPolicy（TEC M3 防自派生扩展）。

    与历史行为一致：``policy_root is None`` 时返回 ``None``（不注入策略），
    除非续跑调度方显式要求收紧 —— ``denied_tools`` 非空或 ``background_mode``
    不是 ``"allow"``。M5 (2026-12-26): ``session_workspace`` 区别于
    ``policy_root`` 时读边界/相对路径基点 = 会话工作区、写入隔离 =
    ``policy_root``（读工区、写 scratch）。

    设计点：
    - ``resolve_tool_call_budget()`` 保持 UI 设置 > env > 默认值的优先级。
    - 拒绝策略（denied_tools / background deny）从 SubagentRunner 注入，
      不依赖 UI 配置 —— 续跑调度方主动决定收窄子 agent 的权限面。
    """
    denied = denied_tools or frozenset()
    has_restriction = bool(denied) or background_mode != BACKGROUND_ALLOW
    if policy_root is None and not has_restriction and not session_workspace:
        return None
    writable = (policy_root,) if session_workspace and policy_root and session_workspace != policy_root else ()
    return ToolPolicy(
        workspace_root=session_workspace or policy_root,
        writable_roots=writable,
        max_tool_calls_per_run=resolve_tool_call_budget(),
        tdd_guard=guard,
        denied_tools=denied,
        background_mode=background_mode,
    )


class SubagentRunner:
    """经 ``LaneExecutor.agent_runner`` 契约执行单个编排子任务。"""

    def __init__(
        self,
        llm_config: Optional[Dict[str, Any]] = None,
        interrupt_event: Optional[asyncio.Event] = None,
        event_sink: Optional[Callable[[AgentEvent], Awaitable[None]]] = None,
        approval_mode: str = "ask",
        session_id: Optional[str] = None,
        context_repo: Optional[Any] = None,
        context_task_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        pause_state: Optional[Any] = None,
        # TEC M3.1: 续跑派发禁用工具 —— 注入到子 agent 的 ToolPolicy.denied_tools。
        # None = 不禁用（保持历史行为）。
        denied_tools: Optional[Iterable[str]] = None,
        # TEC M3.2: 子代理后台派发策略 —— "allow"（默认，历史行为）/ "deny"。
        # "deny" 时子 agent 构造的子 agent 不能再开后台任务。
        background_mode: str = BACKGROUND_ALLOW,
        # P1-6（2026-12-11）：只读验证子代理 —— True 时把 child 的工具注册表
        # 结构性换装为只读集（read_file/list_dir/检索/浏览器，无写/执行工具）。
        # reviewer lane 使用；默认 False 保持历史行为。
        readonly: bool = False,
        # P2-S（2026-12-16）：run 隔离 —— 传给 context_repo.list_pending，
        # 避免并发 run 同名 task_id（t1..tN）的 pending steering 互相注入。
        # 置于签名末尾以免改变既有位置参数顺序。
        run_id: Optional[str] = None,
        # P2-U（2026-12-16）：权限快照（父→子仅收紧交集）与审批通知租约。
        permission_snapshot: Optional[Any] = None,
        approval_lease: Optional[Any] = None,
    ) -> None:
        self._llm_config = llm_config
        # P0-3 (2026-08-20): 取消事件 —— ChatDispatcher._cancelled 传入，
        # 置位后 watcher 调 child.interrupt()，子 run_loop 在下轮迭代顶部
        # 发 FAILED 终止（P0-1 通道）。
        self._interrupt_event = interrupt_event
        # live-events P0: 子 run_loop 中间事件投影回调（SubagentEventSink）。
        # None = 不转发（老调用方/测试兼容，行为与历史一致）。
        self._event_sink = event_sink
        # live-events P1: "ask"（默认，风险工具逐次审批）| "auto"
        # （非危险工具自动批准，危险仍转人工）。经 build_subagent_enforcer
        # 注入 AutoApproveEnforcer。
        self._approval_mode = approval_mode
        # O3 (2026-09-08): 会话归因 —— 透传给 child.run_loop 的 session_id，
        # 经 llm_client 注入 usage_tracker，让子代理的 LLM 消耗落
        # usage_events.session_id（此前恒 NULL，会话级花费统计不含子代理）。
        self._session_id = session_id
        # O1 (2026-09-08): steering 边界投递 —— repo 非 None 且
        # context_task_id 非空时，在 run 启动前与每轮 THINKING 迭代边界，
        # 拉取该任务 pending 的 next_boundary steering 消息注入子代理上下文。
        # 注意 task_id 用 canonical 空间（t1..tN，与 steer 端点/快照一致），
        # 不是 lane 的 "task-<id>" 前缀空间。
        self._context_repo = context_repo
        self._context_task_id = context_task_id
        self._run_id = run_id
        # P2-U：父权限快照（None → 执行时从 settings 现取一次）与审批租约。
        self._permission_snapshot = permission_snapshot
        self._approval_lease = approval_lease
        # M3-Task 5: 记忆归属专家 —— 子代理的私有记忆写入应落在父会话
        # 绑定的专家层，而非上下文缺省值 "primary"。显式传入优先；
        # 为 None 时按「父会话绑定 > 环境工具上下文」解析。
        self._agent_id = agent_id
        # M2.5: 任务级暂停控制器 —— ChatDispatcher 每任务一份，透传给子
        # SageAgent.run_loop（迭代边界 wait_if_paused）。
        self._pause_state = pause_state
        # TEC M3.1: 续跑派发禁用工具 —— 透传到子 agent 的 ToolPolicy.denied_tools。
        self._denied_tools: FrozenSet[str] = frozenset(denied_tools or ())
        # TEC M3.2: 子代理后台派发策略 —— 透传到子 agent 的 ToolPolicy.background_mode。
        self._background_mode = background_mode
        # P1-6: 只读模式 —— child 构造后换装只读工具注册表（reviewer lane）。
        self._readonly = readonly

    async def __call__(self, task: Any, agent_id: Optional[str]) -> Dict[str, Any]:
        """Run one subtask via SageAgent.run_loop; return executor-usable dict.

        Args:
            task: orchestration Task（``parameters["goal"]`` 为目标，
                ``parameters["scratch_dir"]`` 为隔离目录）。
            agent_id: 执行 agent 角色。

        Returns:
            ``{"status": "succeeded", "output": <DONE content>}``

        Raises:
            RuntimeError: agent 不存在/已禁用，或子 agent 未产出 DONE content。
        """
        if not agent_id:
            raise RuntimeError("subagent runner 缺少 agent_id")
        if get_enabled_agent(agent_id) is None:
            raise RuntimeError(f"agent {agent_id!r} 不存在或已禁用，无法派发")
        # M4 (2026-12-26): 能力预检 —— 所选角色缺少任务所需工具（如 researcher
        # 无文件读工具却接本地仓库分析，f62999e2 实测 7 任务全空产出）→ 改派。
        from backend.orchestration.capability_preflight import preflight_agent_for_task

        verdict = preflight_agent_for_task(
            agent_id, str(getattr(task, "description", "") or "")
        )
        if verdict["changed"]:
            logger.warning("子任务能力预检改派: %s", verdict["reason"])
            agent_id = verdict["agent_id"]

        goal = task.parameters.get("goal", "")
        scratch_dir = task.parameters.get("scratch_dir")
        workspace_dir = task.parameters.get("workspace_dir")
        policy_root = workspace_dir or scratch_dir

        # TDD guard: 复用 executor 注入的跨轮 guard（TDD 循环累计证据）；
        # 否则按 workflow_mode 构造新 guard。fast 模式 guard=None（零开销）。
        guard = task.parameters.get("_tdd_guard")
        if guard is None and policy_root is not None:
            workflow_mode = _resolve_workflow_mode(task)
            if workflow_mode == "tdd":
                guard = TddGuard(mode="tdd")

        policy = build_child_tool_policy(
            policy_root,
            guard,
            self._denied_tools,
            self._background_mode,
            task.parameters.get("session_workspace"),
        )

        # 把 guard 写回 parameters，让 executor 在 agent_runner 返回后
        # 读取累计的 TDD 证据快照（TddGuard.snapshot()）。
        if guard is not None:
            task.parameters["_tdd_guard"] = guard

        # P2 Task 1 (2026-08-23): 可选 output_schema —— 非 dict 视为未声明。
        schema = task.parameters.get("output_schema")
        if not isinstance(schema, dict):
            schema = None

        profile = get_enabled_agent(agent_id)
        child_system = compose_system_prompt(specialist_profile=profile)

        user_content = goal
        if schema is not None:
            user_content += _SCHEMA_DIRECTIVE + json.dumps(
                schema, ensure_ascii=False
            )
        # RT9 (round7): 重试带失败上下文 —— executor 在 lane 重试时写入
        # task.parameters["retry_hint"]；缺省（首次执行）无该键，prompt
        # 与旧版逐字一致。
        retry_hint = task.parameters.get("retry_hint")
        if isinstance(retry_hint, dict) and retry_hint.get("last_error"):
            user_content = (
                f"【重试 · 第 {retry_hint.get('attempt', '?')} 次】上次执行失败："
                f"{retry_hint.get('last_error')}\n"
                "请调整方法，避免重蹈覆辙。\n\n" + user_content
            )
        # P2: 父任务交接背景（规划层级父任务）——仅供参考，不是新指令。
        # 缺省键时 prompt 与旧版逐字一致。
        handoff_context = task.parameters.get("handoff_context")
        if isinstance(handoff_context, str) and handoff_context.strip():
            user_content = handoff_context.strip() + "\n\n" + user_content
        # M12 (2026-12-04): 事实账本回读 —— 规划期已确认的事实随任务包下发，
        # 子代理可直接作为依据，避免重复侦察。缺省键时 prompt 与旧版逐字一致。
        fact_context = task.parameters.get("fact_context")
        if isinstance(fact_context, str) and fact_context.strip():
            user_content = (
                "【事实账本 · 规划期已确认（可作为事实依据）】\n"
                f"{fact_context.strip()}\n\n" + user_content
            )

        # C1（2026-12-05）：上游依赖任务的输出注入 —— 让 DAG 的依赖真正
        # 传递信息，而不只是执行顺序。缺省键时 prompt 与旧版逐字一致。
        user_content = _with_upstream_results(user_content, task)

        agent_cls = load_attr(_AGENT_MODULE, "SageAgent", globals())
        child_kwargs: Dict[str, Any] = {"agent_id": agent_id, "policy": policy}
        # P1-6：只读 reviewer 不需要记忆栈/全量注册表 —— bare 构造后再换装
        # 只读表（省一次全量注册 + MCP 冷启动）；老签名桩不支持 bare 时跳过。
        if self._readonly and func_accepts_kwarg(agent_cls, "bare"):
            child_kwargs["bare"] = True
        # M2.5: 窄签名测试桩不含 pause_state —— 探测后透传。
        if self._pause_state is not None and func_accepts_kwarg(
            agent_cls, "pause_state"
        ):
            child_kwargs["pause_state"] = self._pause_state
        child = agent_cls(**child_kwargs)
        # P1-6（2026-12-11）：只读验证子代理 —— 结构性换装只读工具注册表。
        # 工作区根优先用本任务的 policy_root（reviewer 由 run_review 传编排
        # workspace；缺省退化为临时 scratch，只读且不写用户工作区）。
        if self._readonly:
            from backend.tools.agent_tool import build_readonly_tool_registry

            readonly_policy = (
                ToolPolicy(workspace_root=str(policy_root)) if policy_root else None
            )
            readonly_registry = build_readonly_tool_registry(readonly_policy)
            child.tool_registry = readonly_registry
            child._owned_workspace_root = getattr(  # noqa: SLF001 — 生命周期元数据
                readonly_registry, "_owned_workspace_root", None
            )
        # P2-S（2026-12-16）：子代理 report 工具（子→父运行中汇报）——
        # specialist profile 的工具白名单默认不含 report，仅当子代理真实
        # 工具注册表含 report 时补进白名单并追加沟通约定指令（测试桩/
        # 只读换装注册表无 report → 零感知，prompt 逐字不变）。
        # 注意：先于 P2-U 权限快照构造执行 —— 快照允许集须包含 report。
        if ensure_report_tool_visible(child):
            user_content += REPORT_DIRECTIVE
        # P2-U（2026-12-16）：权限快照（仅收紧交集）+ 审批租约注入。
        # 真实 SageAgent 具备 build_permission_enforcer_from_snapshot；测试桩
        # 无该方法 → 保持旧路径（逐字不变）。
        snapshot_builder = getattr(
            child, "build_permission_enforcer_from_snapshot", None
        )
        snapshot_applied = False
        if callable(snapshot_builder):
            try:
                effective = self._child_permission_snapshot(child)
                if effective is not None:
                    base_enforcer = snapshot_builder(effective)
                    if self._approval_mode == "auto":
                        from backend.orchestration.subagent_approval import (
                            AutoApproveEnforcer,
                        )

                        child.permission_enforcer = AutoApproveEnforcer(
                            base_enforcer
                        )
                    else:
                        child.permission_enforcer = base_enforcer
                    snapshot_applied = True
            except Exception as exc:  # noqa: BLE001 — 快照失败回落旧路径
                logger.warning("子代理权限快照构建失败（回落旧路径）: %s", exc)
        # live-events P1: auto 模式注入自动批准包装 enforcer（非危险工具
        # 放行，破坏性/可疑/边界升级仍转人工）。构造失败 → None → 子代理
        # 走默认路径（从 settings 现读，逐次审批）。快照路径已应用时跳过。
        if not snapshot_applied and self._approval_mode == "auto":
            from backend.orchestration.subagent_approval import build_subagent_enforcer

            auto_enforcer = build_subagent_enforcer("auto")
            if auto_enforcer is not None:
                child.permission_enforcer = auto_enforcer
        # P2-U：审批租约（通道不可投递即 fail-closed；任务结束由调用方释放）。
        if self._approval_lease is not None:
            with contextlib.suppress(Exception):  # 测试桩不可写属性时忽略
                child.approval_lease = self._approval_lease
        history = task.parameters.get("history")
        if (
            isinstance(history, list)
            and history
            and all(isinstance(message, dict) for message in history)
        ):
            trimmed = history[1:][-MAX_REPLAY_MESSAGES:]
            messages = [history[0], *trimmed, {"role": "user", "content": user_content}]
        else:
            messages = [
                {"role": "system", "content": child_system},
                {"role": "user", "content": user_content},
            ]
        collected: List[str] = []
        last_error: Optional[str] = None

        # O1: run 启动前投递一次 —— 捕获任务启动前（排队/确认窗口期）
        # 已写入的 pending steering。
        self._deliver_pending_context(messages)

        # O3: session_id 仅在非空且 run_loop 接受时透传 —— 兼容只接受
        # (messages, max_iterations, llm_config) 的测试桩/老调用方。
        run_kwargs: Dict[str, Any] = {"llm_config": self._llm_config}
        if self._session_id and run_loop_accepts_session_id(child):
            run_kwargs["session_id"] = self._session_id

        # P0-3 (2026-08-20): interrupt watcher —— 与 child.run_loop 并发，
        # 取消事件到达即置位子 agent 中断标志；正常结束时 finally 撤销。
        # 2026-10-16: watcher 内部显式捕获 CancelledError，finally 中 await
        # watcher 确保 cancel 完成，防止异常路径下任务泄漏。
        watcher: Optional[asyncio.Task] = None
        if self._interrupt_event is not None:
            async def _watch() -> None:
                try:
                    await self._interrupt_event.wait()
                    child.interrupt()
                except asyncio.CancelledError:
                    # 显式捕获，避免 CancelledError 泄漏到事件循环
                    pass

            watcher = asyncio.create_task(_watch())

        # M3-Task 5: 子代理的记忆归属跟随父专家 —— 改写工具上下文的
        # agent_id，使子代理的 memory 工具写入父专家的私有层而非
        # primary。token 必须在 finally 里 reset，避免泄漏到后续调用。
        ctx_token = self._bind_child_tool_context()

        try:
            async for evt in child.run_loop(messages, **run_kwargs):
                # live-events P0: 中间事件投影转发（acting/observing/审批/
                # 提问/failed → 聊天镜像 + canonical task.step.*）。sink
                # 自身吞错（观测绝不杀死执行）；None = 老调用方不转发。
                if self._event_sink is not None:
                    await self._event_sink(evt)
                # O1: THINKING 事件 = 一次 LLM 迭代的边界 —— 在边界拉取
                # pending steering 注入下一轮上下文（messages 就地修改，
                # 下轮 THINKING 前的 LLM 调用自然带上）。
                if (
                    self._context_repo is not None
                    and evt.state.value == "thinking"
                ):
                    self._deliver_pending_context(messages)
                if evt.state.value == "done" and evt.content:
                    collected.append(evt.content)
                elif evt.state.value == "failed" and evt.error:
                    last_error = evt.error
        finally:
            if ctx_token is not None:
                from backend.tools.context import reset_tool_context

                reset_tool_context(ctx_token)
            if watcher is not None:
                watcher.cancel()
                # 等待 cancel 完成，避免任务泄漏
                with contextlib.suppress(asyncio.CancelledError):
                    await watcher
            # P1-6：只读 reviewer 在无工作区根时退化为自有临时工作区 ——
            # 用后清理，避免每次复核遗留临时目录。
            if self._readonly:
                owned_root = getattr(child, "_owned_workspace_root", None)
                if owned_root:
                    from backend.tools.agent_tool import _cleanup_subagent_workspace

                    _cleanup_subagent_workspace(owned_root)

        if not collected:
            if self._interrupt_event is not None and self._interrupt_event.is_set():
                raise RuntimeError("subtask interrupted by user")
            raise RuntimeError(last_error or "子 agent 未产出 DONE content")

        raw_output = "\n\n".join(collected)
        structured = self._structured_output(raw_output, schema, task)
        return {
            "status": "succeeded",
            "output": structured if structured is not None else raw_output,
            "messages": messages,
        }

    def _child_permission_snapshot(self, child: Any) -> Optional[Any]:
        """P2-U：子代理生效权限快照 = 父快照（缺失则现取 settings）∩ 子 profile。

        父快照为 dispatch 时钉死的 ``PermissionSnapshot``；仅收紧交集保证子
        永不放宽父权限（mode 取更严、子规则只加 deny/ask、允许集取交）。
        任何失败返回 None → 调用方回落旧路径。
        """
        try:
            from backend.tools.permission_snapshot import (
                snapshot_from_settings,
                tighten_with_profile,
            )
        except Exception:  # noqa: BLE001 — 导入失败回落旧路径
            return None
        parent = self._permission_snapshot
        if parent is None:
            try:
                parent = snapshot_from_settings()
            except Exception as exc:  # noqa: BLE001 — 捕获失败回落旧路径
                logger.debug(
                    "子代理父权限快照缺失且 settings 捕获失败: %s", exc
                )
                return None
        profile = getattr(child, "profile", None)
        return tighten_with_profile(parent, profile)

    def _resolve_memory_agent_id(self) -> str:
        """解析子代理的记忆归属专家 id（M3-Task 5）。

        优先级：显式 ``agent_id`` > 父会话绑定专家 > 环境工具上下文 > 主助手。

        父会话绑定优先于环境上下文 —— 后者的 ``agent_id`` 缺省是
        ``"primary"``（构造点漏解析时静默归到主助手），以会话绑定为准
        才能保证专家的私有记忆不被误写进 primary 层。
        """
        if self._agent_id:
            return self._agent_id
        if self._session_id:
            try:
                return resolve_bound_specialist(self._session_id)
            except Exception as exc:  # noqa: BLE001 — 解析失败降级，不阻塞子任务
                logger.debug("解析父会话专家绑定失败（回落环境上下文）: %s", exc)
        from backend.tools.context import current_tool_context

        ctx = current_tool_context()
        if ctx is not None and ctx.agent_id:
            return ctx.agent_id
        return PRIMARY_AGENT_ID

    def _bind_child_tool_context(self) -> Optional[Any]:
        """把父专家身份绑进子代理的工具上下文（M3-Task 5）。

        只在**已有**上下文时改写 —— 不凭空造一个上下文：凭空造会让
        office / file 等按 ``ctx.session_id`` 授权的工具在原本 fail-closed
        的后台路径上拿到授权。无上下文时 memory 工具本就会拒绝读写，
        不存在跨专家泄漏。

        Returns:
            ``set_tool_context`` 的 token（调用方需在 finally 里 reset）；
            无需改写时返回 None。
        """
        from backend.tools.context import current_tool_context, set_tool_context

        ctx = current_tool_context()
        if ctx is None:
            return None
        agent_id = self._resolve_memory_agent_id()
        if ctx.agent_id == agent_id:
            return None
        try:
            rebound = dataclasses.replace(ctx, agent_id=agent_id)
        except (AttributeError, TypeError) as exc:
            logger.warning("子代理工具上下文改写失败（沿用原上下文）: %s", exc)
            return None
        return set_tool_context(rebound)

    def _deliver_pending_context(self, messages: List[Dict[str, Any]]) -> None:
        """O1 (2026-09-08): 拉取 pending steering 消息注入子代理上下文。

        每条消息以 user role 追加（带来源/类型前缀），随后 mark_delivered
        完成 pending → delivered 生命周期迁移。任何失败只 debug 降级 ——
        steering 是增强能力，绝不因此杀死或阻塞子任务。repo 未接线
        （None）时不做任何事（老调用方/测试零感知）。
        """
        if self._context_repo is None or not self._context_task_id:
            return
        # P2-S：run 隔离 —— repo 支持 run_id 过滤时传入（旧测试桩窄签名
        # 经 func_accepts_kwarg 探测后保持原调用形状；探测为 True 后的
        # TypeError 不二次回退，交下方统一降级）。
        _list_kwargs: Dict[str, Any] = {"apply_mode": "next_boundary"}
        if self._run_id and func_accepts_kwarg(
            self._context_repo.list_pending, "run_id"
        ):
            _list_kwargs["run_id"] = self._run_id
        try:
            pending = self._context_repo.list_pending(
                self._context_task_id, **_list_kwargs
            )
        except Exception as exc:  # noqa: BLE001 — 拉取失败降级
            logger.debug(
                "steering 拉取失败（忽略）task=%s: %s", self._context_task_id, exc
            )
            return
        for message in pending:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"【父代理/用户补充 · {message.message_type}】"
                        f"{message.content_redacted}"
                    ),
                }
            )
            try:
                self._context_repo.mark_delivered(message.context_id)
            except Exception as exc:  # noqa: BLE001 — 迁移失败降级
                logger.debug(
                    "steering mark_delivered 失败（忽略）ctx=%s: %s",
                    message.context_id,
                    exc,
                )
            logger.info(
                "steering 已投递 task=%s ctx=%s type=%s",
                self._context_task_id,
                message.context_id,
                message.message_type,
            )

    @staticmethod
    def _structured_output(
        raw_output: str,
        schema: Optional[Dict[str, Any]],
        task: Any,
    ) -> Optional[str]:
        """schema 声明时提取+校验 JSON；通过返回紧凑 JSON，否则降级原文（None）。

        校验失败只 warning 不 fail —— 结构化是增强而非硬约束，降级保证子任务
        仍产出可用结果（brief Task 1 语义：失败降级原文）。
        """
        if schema is None:
            return None
        payload = extract_json_payload(raw_output)
        if payload is None:
            SubagentRunner._warn_structured_failure(task)
            return None
        try:
            validator = load_attr(_VALIDATOR_MODULE, "validate_against_schema", globals())
            errors = validator(payload, schema)
        except Exception as exc:  # noqa: BLE001 — validator 失败必须降级原文
            logger.warning(
                "子任务 %s 结构化输出校验异常，降级原文: %s",
                getattr(task, "task_id", "?"),
                exc,
            )
            return None
        if not errors:
            return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        SubagentRunner._warn_structured_failure(task)
        return None

    @staticmethod
    def _warn_structured_failure(task: Any) -> None:
        """记录结构化输出提取/校验失败，调用方随后保留原文。"""
        logger.warning(
            "子任务 %s 结构化输出校验失败，降级原文",
            getattr(task, "task_id", "?"),
        )


async def run_lane_with_retry(
    executor: LaneExecutor,
    lane: Lane,
    agent_id: Optional[str],
    backoff_secs: Optional[List[int]] = None,
    *,
    heartbeat_interval_s: float = 60.0,
    on_retry: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """执行 lane 并在 executor 返回 ``retrying`` 时循环再调（retry 语义）。

    ``LaneExecutor._handle_failure`` 的 retry 分支把 lane 重置为 READY 并返回
    ``{"status": "retrying"}``——重试由调用方**再调 execute_lane 触发**（lane
    调度器模型，非循环内自动重跑）。本 helper 封装该循环；retry_count 累积在
    lane.metadata，max_retries 耗尽后 executor 返回 failed 终态。

    RT10 (round7): ``backoff_secs`` 非空时按 ``RecoveryPolicy.retry_backoff_secs``
    在重试前退避（索引按 retry_count-1 取，越界取末位）——该字段自 2026-08
    声明以来一直无消费者，重试是立即连发。退避计入任务 wall-clock 超时预算
    （O2 的 wait_for 包裹整个 _run_subagent），不会失控。

    ``heartbeat_interval_s``：执行期间 lane 心跳 pinger 的刷新间隔（默认
    60s；测试可注入短间隔以验证启动/停止）。

    ``on_retry``：2026-12-08 —— 每当 executor 返回 ``retrying``（下一次
    尝试前）回调一次，携带 result dict。调用方据此发布 canonical
    ``task.retrying`` 事件；回调异常只记 debug，绝不影响重试循环。
    """
    # 2026-12-06：心跳生产端接线 —— LaneHeartbeat.last_ping_at 此前只在
    # mark_running 时初始化一次，运行超过 stalled_after（默认 300s）的 lane
    # 会被 HeartbeatMonitor 误判 STALLED。pinger 与执行尝试同生命周期
    # （覆盖正常返回、重试退避、失败/取消全部路径），finally 中取消。
    registry = getattr(executor, "lane_registry", None)
    pinger = (
        LaneHeartbeatPinger(
            registry, lane.lane_id, interval_s=heartbeat_interval_s
        )
        if registry is not None
        else None
    )
    if pinger is not None:
        pinger.start()
    try:
        result = await executor.execute_lane(lane, agent_id)
        while result.get("status") == "retrying":
            # 2026-12-08：重试前回调（canonical task.retrying 生产端）。
            if on_retry is not None:
                try:
                    on_retry(result)
                except Exception as exc:  # noqa: BLE001 — 观测不得影响重试
                    logger.debug("on_retry 回调失败 lane=%s: %s", lane.lane_id, exc)
            if backoff_secs:
                attempt = result.get("retry_count") or len(backoff_secs)
                try:
                    index = max(0, int(attempt) - 1)
                except (TypeError, ValueError):
                    index = 0
                delay = backoff_secs[min(index, len(backoff_secs) - 1)]
                if delay > 0:
                    logger.info(
                        "lane %s 第 %s 次重试前退避 %ds", lane.lane_id, attempt, delay
                    )
                    await asyncio.sleep(delay)
            result = await executor.execute_lane(lane, agent_id)
        return result
    finally:
        if pinger is not None:
            await pinger.stop()
