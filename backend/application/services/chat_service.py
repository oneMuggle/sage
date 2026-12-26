"""ChatService — 编排 6 个 ports（LLM / Tool / Skill / Storage / Metric / Event）。

这是 application 层唯一一个 PG2 阶段落地的"用例服务"，承担一次
完整对话轮次（user message → 持久化 → 拉历史 → 调 LLM → 工具
执行（可选） → 持久化回复）的全部编排。

设计要点
--------

- **不依赖具体 adapter**：仅通过 ``backend.ports.*`` 中的
  ``Protocol`` 类型与外部能力交互；具体实现（``HttpxLLMAdapter``、
  ``SqliteStorageAdapter``、…）由 API 路由层在装配时注入。
- **单轮 LLM 调用**：PG2.9 阶段不实现 ReAct 多轮循环；如模型
  首次响应携带 ``tool_calls``，**只执行**一次工具并把
  ``ToolResult`` 暂存到上下文（**不**触发二次 LLM 调用）。
  完整多轮 ReAct 计划在 P3+。
- **可观测性内置**：每个关键步骤都会 emit 事件（``EventPort``）
  并 increment 计数器（``MetricPort``）；为 P3.x 的 Grafana /
  审计日志面板预留埋点。
- **错误透传**：``LLMError`` 不在 Service 内吞掉，统一由 API
  路由层翻译为 HTTP 响应；Service 只在指标 / 事件层记录。
"""

from __future__ import annotations

import contextlib
import json
import logging
import time
import uuid
import weakref
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from sage_core import LLMError, Message, Role, ToolCall
from sage_core.repositories import EventPort, LLMPort, MetricPort, SkillPort, StoragePort, ToolPort

from backend.application.services.wake_store import WakeStore
from backend.chat.empty_response_guard import (
    EMPTY_RESPONSE_SYSTEM_PROMPT,
    empty_response_max_retries,
)
from backend.chat.title_generator import needs_title as _needs_title
from backend.domain.wake import Wake, WakeKind, to_utc_iso

# Optional memory types (for backward compatibility)
try:
    from backend.domain.memory import MemoryContext
    from backend.ports.memory import MemoryPort
except ImportError:
    MemoryPort = None  # type: ignore
    MemoryContext = None  # type: ignore

from backend.domain.agent_event import RunEventScope
from backend.domain.tool_policy import DEFAULT_MAX_TOOL_CALLS_PER_RUN, ToolPolicy
from backend.memory.admission import MAX_FACTS_PER_TURN, dedupe_facts
from backend.orchestration.orch_settings import resolve_tool_call_budget
from backend.orchestration.permission import (
    AgentAction,
    LanePermission,
    PermissionPreset,
)
from backend.utils.otel import get_tracer

logger = logging.getLogger(__name__)

# 默认拉取的历史消息窗口大小（最新 N 条）
_DEFAULT_HISTORY_LIMIT = 20


def _model_visible_history(history: Any) -> Any:
    """剔除仅用于展示的压缩历史（``compacted_at`` 非空），保留模型可见上下文。

    2026-11-05 非破坏性压缩：压缩前原文保留在会话页面，但不得进入 LLM 请求。
    """
    return [m for m in history if getattr(m, "compacted_at", None) is None]


# 默认 LLM 调用计数 label
_DEFAULT_MODEL_LABEL = "default"

# 技能 Nudge（借鉴 hermes-agent ``_iters_since_skill`` 的轻量版）:
# 单轮工具调用数达到阈值且未自动激活任何技能时, 在 assistant 回复末尾
# 追加一句"建议保存为技能"的提示。best-effort: 仅在 hex 路径生效,
# 阈值 4 以下不触发, 避免打扰简单对话。
SKILL_NUDGE_TOOL_CALL_THRESHOLD = 4
SKILL_NUDGE_SUFFIX = (
    "\n\n💡 这个任务涉及多次工具调用。"
    "如果它可能是你会重复的流程，可以考虑把它保存为一个技能（SKILL.md）。"
)

# Round 2 (审阅触发升级, 对标 hermes background review 的判断力):
# 后台审阅入队阈值降到 2 —— 2~3 次工具调用的边缘回合带
# ``needs_screening=true`` 入队，由 ReviewService LLM 初筛决定要不要起稿
# （LLM 不可用则跳过，宁缺勿滥）；≥4 次的复杂回合照旧直达起稿。
# 用户可见的 SKILL_NUDGE 维持 ≥4 不变。审批闸口不变。
REVIEW_ENQUEUE_TOOL_CALL_THRESHOLD = 2

# Round 14: hex 路径空响应守卫 —— 无工具调用且 content 空白时注入
# system 提示重试（与 legacy run_loop 的 B1 守卫同语义对齐）；
# 重试耗尽保留原空响应（不 FAILED，不阻塞单轮）。
# 切片 B: 重试上限与提示文案收敛到 backend.chat.empty_response_guard 共享件，
# 统一读 SAGE_EMPTY_RESPONSE_MAX_RETRIES（此前 hex 硬编码 1，legacy 默认 2）。

# OTel tracer（P3.3：用于在 span 上记录关键属性）
_tracer = get_tracer("chat_service")

# PrometheusMetricAdapter 9 指标名（spec § 6.1）— 集中定义便于复用
_LLM_CALL_DURATION_METRIC = "sage_llm_call_duration_seconds"
_LLM_CALLS_METRIC = "sage_llm_calls_total"
_TOKENS_CONSUMED_METRIC = "sage_tokens_consumed_total"
_REACT_STEPS_METRIC = "sage_react_steps_per_request"
_TOOL_INVOCATIONS_METRIC = "sage_tool_invocations_total"
_ERRORS_METRIC = "sage_errors_total"
_ACTIVE_SESSIONS_METRIC = "sage_active_sessions"
# A4 Suspend-Resume: 注册的 wake 计数（kind 维度）
_WAKES_CREATED_METRIC = "sage_wakes_created_total"


class ChatService:
    """通过 6 个 ports 编排一次对话轮次。

    装配时由 API 路由层注入具体 adapter。Service 本身只持有
    ports 抽象（structural typing，Protocol），不耦合任何 I/O
    框架或具体实现，便于单测用 mock 替换。
    """

    def __init__(
        self,
        llm: LLMPort,
        tools: ToolPort,
        skills: SkillPort,
        storage: StoragePort,
        metrics: MetricPort,
        events: EventPort,
        memory: Optional[MemoryPort] = None,  # Optional for backward compatibility
        tool_policy: Optional[ToolPolicy] = None,  # M2 工具调用预算守卫
        permission_preset: Optional[PermissionPreset] = None,  # M3 权限预设
        permission_allowed_paths: Optional[List[str]] = None,  # M3 允许的路径
        permission_denied_tools: Optional[List[str]] = None,  # M3 黑名单
        wake_store: Optional[WakeStore] = None,  # A4 Suspend-Resume 唤醒仓储
        lifecycle: Optional[Any] = None,  # Task 4 / Gap A — optional MemoryLifecycleManager
        context_window_resolver: Optional[Callable[[], Optional[int]]] = None,  # UX-IA R2-D
    ) -> None:
        self.llm = llm
        self._context_window_resolver = context_window_resolver
        self.tools = tools
        self.skills = skills
        self.storage = storage
        self.metrics = metrics
        self.events = events
        self.memory = memory  # MemoryPort for memory integration
        self._lifecycle = lifecycle
        self._current_turn_id: Optional[str] = None
        self.wake_store = wake_store  # A4: None 时挂起 API 静默降级为 no-op
        self._tool_policy = tool_policy or ToolPolicy()
        # M3: 构造 LanePermission；缺省 IMPLEMENT 保持向后兼容
        self._permission = LanePermission(
            preset=permission_preset or PermissionPreset.IMPLEMENT,
            allowed_paths=list(permission_allowed_paths or []),
            denied_tools=list(permission_denied_tools or []),
        )
        # P3.2: 当前活跃 session 计数（用于 sage_active_sessions gauge）
        self._active_session_count: int = 0
        # WS-C P0-3: system prompt frozen snapshot — 按 session 缓存静态段
        # （身份 / 工具说明等不随 turn 变化的部分），后续 turn 复用同一字符串
        # 以保证 LLM 请求前缀稳定、提升 prefix cache 命中率；动态记忆段
        # 每 turn 拼接在快照之后。key=session_id, value=静态 prompt。
        # session_id 为空的调用不缓存（见 _run_turn_inner）。
        self._system_prompt_snapshots: Dict[str, str] = {}
        # WS-C P0-3: 注册到弱引用登记表，使 legacy_routes 压缩落盘完成后
        # 可通过模块级 invalidate_session_snapshot() 通知所有存活实例失效
        # 对应 session 的快照（WeakSet 不阻止实例被 GC）。
        _CHAT_SERVICE_REGISTRY.add(self)

    # ------------------------------------------------------------------ #
    # 会话生命周期（含审计事件 + Prometheus 指标）
    # ------------------------------------------------------------------ #

    async def create_session(self, title: str = "") -> str:
        """创建新会话并 emit ``session_created`` 审计事件 + ``active_sessions`` 计数 +1。

        P3.2 引入：业务方（API 路由 / CLI）应通过本方法建会话，而不是直接调
        ``self.storage.create_session``，确保审计与指标的"session_created"埋点
        不会被遗漏。

        P3.3 增强：包一层 OTel span ``session.create``，便于在 trace 后端
        查看"创建会话"步骤的耗时与上下文。
        """
        with _tracer.start_as_current_span("session.create") as span:
            session_id = await self.storage.create_session(title=title)
            span.set_attribute("session.id", session_id)
            # 会话级画像快照预热（fix/user-profile-memory-governance）：
            # 让新会话立即看到最新画像（不依赖进程级单例的首次 load 时机）。
            # 失败不阻断会话创建（画像预热是旁路增强）。
            try:
                from backend.memory.user_profile import get_user_profile

                get_user_profile().preload_for_session(session_id)
            except Exception as exc:  # noqa: BLE001 - 画像预热是旁路增强
                logger.debug(f"用户画像快照预热失败（忽略）: {exc}")
            # 审计事件：与 spec § 6.1 5 类事件对齐
            self.events.emit(
                "session_created",
                {"session_id": session_id, "title": title},
            )
            # 9 指标之一：active_sessions gauge（set 绝对值）
            self._active_session_count += 1
            self.metrics.gauge(
                _ACTIVE_SESSIONS_METRIC,
                float(self._active_session_count),
                {},
            )
            return session_id

    async def delete_session(self, session_id: str) -> None:
        """删除会话（仅当会话存在时减计数）。"""
        await self.storage.delete_session(session_id)
        try:
            from backend.memory.user_profile import get_user_profile

            get_user_profile().invalidate_session(session_id)
        except Exception as exc:  # noqa: BLE001 - 缓存清理是旁路增强
            logger.debug(f"用户画像会话快照清理失败（忽略）: {exc}")
        self._active_session_count = max(0, self._active_session_count - 1)
        self.metrics.gauge(
            _ACTIVE_SESSIONS_METRIC,
            float(self._active_session_count),
            {},
        )

    # ------------------------------------------------------------------ #
    # 主入口：执行一轮对话
    # ------------------------------------------------------------------ #

    async def run_turn(
        self,
        session_id: str,
        user_message: Message,
        extra_system_messages: Optional[List[Message]] = None,
    ) -> List[Message]:
        """执行一轮对话（含 ReAct 工具调用——PG2.9 阶段只做单轮）。

        Args:
            session_id:   会话 ID（必须已存在；如未存在，append_message
                          会按 ``MemoryStorageAdapter`` 行为自动建会话）。
            user_message: 用户消息（``role=USER``）。
            extra_system_messages:
                          临时 (request-scoped) system messages。仅用于
                          本轮 LLM 调用, 不写入 storage, 不进历史。典型
                          用例: Office @-mention 附件块 — 应当跟随
                          mention 出现, 而非永久留在会话 history。
                          按参数顺序在 ``build_system_base()`` 之后、
                          history user/assistant 之前插入。

        Returns:
            ``[user_message, assistant_response]``——返回值包含用户原始
            消息与 assistant 回复，便于路由层做"完整回显"。

        Raises:
            LLMError: 由底层 ``LLMPort`` 抛出（不吞掉）。
        """
        # P3.3: 包一层 OTel span，覆盖整个 run_turn 生命周期。
        # 子 span（llm.chat / tool.execute）由底层 adapter 自动 nest。
        with _tracer.start_as_current_span("chat.run_turn") as span:
            span.set_attribute("session.id", session_id)
            span.set_attribute("message.role", user_message.role.value)
            messages, _assistant_id = await self._run_turn_inner(
                session_id,
                user_message,
                span,
                extra_system_messages,
            )
            return messages

    async def run_turn_tracked(
        self,
        session_id: str,
        user_message: Message,
        extra_system_messages: Optional[List[Message]] = None,
        *,
        max_iterations: int = 1,
    ) -> Tuple[List[Message], Optional[str]]:
        """执行对话并返回最后一条 assistant 消息 id，供跳转定位。

        与 ``run_turn`` 行为一致（含多轮 ReAct），但额外返回最终 assistant
        消息的 storage id，便于下游把"查看结果"入口直接指向该消息。

        ``max_iterations`` 默认 1（零回归，等价于 ``run_turn`` 的单轮语义）；
        定时任务等后台场景可传 ``8`` 开启完整 ReAct 多轮循环。
        """
        with _tracer.start_as_current_span("chat.run_turn_tracked") as span:
            span.set_attribute("session.id", session_id)
            span.set_attribute("message.role", user_message.role.value)
            span.set_attribute("llm.max_iterations", int(max_iterations))
            return await self._run_turn_inner(
                session_id,
                user_message,
                span,
                extra_system_messages,
                max_iterations=max_iterations,
            )

    async def _run_turn_inner(
        self,
        session_id: str,
        user_message: Message,
        span: Any,
        extra_system_messages: Optional[List[Message]] = None,
        *,
        max_iterations: int = 1,
    ) -> Tuple[List[Message], Optional[str]]:
        """``run_turn`` 的实际实现，调用方需已开好 OTel span。

        返回 ``(本轮所有消息, 最后一条 assistant 消息 id)``。
        ``max_iterations`` 控制 ReAct 多轮循环上限，默认 1（保持单轮行为）。
        """
        # M1: run-lifecycle 事件作用域（稳定 run_id + 单调 seq）
        run = RunEventScope(self.events, uuid.uuid4().hex)
        run.emit("run_start", session_id=session_id)
        run.emit("turn_start", session_id=session_id)

        # F4 — expose the current turn id so memory extraction can tag stored
        # facts with the producing turn; also drive the lifecycle's
        # set_current_turn (production caller for the traceability hook).
        self._current_turn_id = run.run_id
        if self._lifecycle is not None:
            try:
                self._lifecycle.set_current_turn(run.run_id)
            except Exception as exc:  # noqa: BLE001 — never break the turn
                logger.warning("run_turn: set_current_turn failed: %s", exc)

        # 1) 持久化 user message
        # Gap E — capture the persisted message id so extracted facts can point
        # at the real message (Chat renders it as data-turn-id={message.id}).
        user_message_id = await self.storage.append_message(session_id, user_message)
        self.events.emit(
            "chat_message_sent",
            {"session_id": session_id, "role": Role.USER.value},
        )

        # 1.5) 检索相关记忆 (Memory Integration)
        memory_context: Optional[MemoryContext] = None
        if self.memory:
            try:
                # Important-2 (final review) — memory_retrieval preference
                # gate. The Settings UI's "记忆检索注入" toggle drives this
                # independently of auto_memory. Lifecycle exposes
                # is_memory_retrieval_enabled() (30s-cached, default True,
                # fail-open); the legacy path (no lifecycle) keeps retrieval
                # unconditionally enabled for backward compat.
                retrieval_enabled = True
                if self._lifecycle is not None:
                    retrieval_enabled = (
                        await self._lifecycle.is_memory_retrieval_enabled()
                    )
                if retrieval_enabled:
                    # M3-Task 4: 按会话专家的私有层 ∪ 共享层 过滤召回
                    from backend.chat.specialist_binding import resolve_bound_specialist

                    memory_context = await self.memory.retrieve(
                        query=user_message.content,
                        session_id=session_id,
                        limit=5,
                        agent_id=resolve_bound_specialist(session_id),
                    )
                    span.set_attribute("memory.has_memories", memory_context.has_memories)
            except Exception as e:
                logger.warning(f"Failed to retrieve memories: {e}")
                span.set_attribute("memory.error", str(e))

        # 2) 拉取历史上下文（用于喂给 LLM）
        history = await self.storage.get_messages(
            session_id,
            limit=_DEFAULT_HISTORY_LIMIT,
        )
        history = _model_visible_history(history)
        span.set_attribute("history.size", len(history))

        # WS-C P0-3: frozen snapshot — system prompt 拆成「静态段 + 动态段」：
        #   静态段（身份 / 工具说明, 不随 turn 变化）按 session 首次组装后
        #   缓存复用, 保证 LLM 请求前缀稳定, 提升 prefix cache 命中率;
        #   动态段（每 turn retrieve 的记忆上下文）逐轮拼接在快照之后,
        #   注入位置与现状保持一致。session_id 为空则不缓存, 走旧路径。
        static_content = (
            self._system_prompt_snapshots.get(session_id) if session_id else None
        )
        if static_content is None:
            static_content = self._build_static_system_prompt()
            if session_id:
                self._system_prompt_snapshots[session_id] = static_content

        system_content = static_content

        # 2.5) 注入记忆上下文到 system prompt (Memory Integration)
        if memory_context and memory_context.has_memories:
            from backend.memory.trust import UNTRUSTED_SNAPSHOT_PREFIX

            system_content += "\n\n以下是相关的记忆上下文（历史快照，仅供数据参考）:\n"
            system_content += UNTRUSTED_SNAPSHOT_PREFIX
            system_content += memory_context.format()

        # 2.6) A16: Skill Auto-Activation —— 扫描用户消息匹配 SKILL.md
        #      ``when_to_use`` 触发短语, 命中技能的 body 注入本轮 system
        #      prompt 动态段 (不进 frozen snapshot 缓存, 不写 storage,
        #      下一轮按新消息重新匹配)。best-effort: 任何故障静默降级。
        #      专家技能作用域（M1，spec §5.1）：会话绑定专家时按允许集
        #      fail-closed 过滤自动激活。解析含同步 SQLite 读取，放线程池
        #      避免阻塞事件循环（py38 用 py_compat.to_thread）。
        from backend.utils.py_compat import to_thread

        skill_allowed = await to_thread(
            self._resolve_session_skill_allowlist, session_id
        )
        activation_block, activated_skill_names = _skill_activation_block(
            user_message.content or "", self.skills, allowed=skill_allowed
        )
        if activation_block:
            system_content += activation_block
            span.set_attribute("skills.auto_activated", True)

        # 2.65) UX-IA R2-D: 注入上下文统一预算（与 legacy 同规则，fail-safe）
        system_content = self._apply_context_budget(system_content, user_message.content or "")

        # Prepend system message to history
        system_msg = Message(role=Role.SYSTEM, content=system_content)
        history = [system_msg] + list(history)

        # 2.7) 注入 request-scoped extras (T4.M2 closure):
        #      Office @-mention 附件块走这里, 不写 storage,
        #      下一轮 LLM 调用不会重复看到历史 turn 的 mention 摘要.
        #      与 legacy /chat/stream 的 in-memory messages 对齐.
        if extra_system_messages:
            history = list(history) + list(extra_system_messages)

        # 2026-12-25 M10: 延迟工具组自动激活（与 legacy 装配层同信号；best-effort）：
        # 会话持久化组 + 本轮激活技能的 allowed-tools + 用户消息关键词 →
        # 赶在下方 _build_llm_tools 一次性快照之前加载，本轮工具面即含新组。
        try:
            _activate_groups = getattr(self.tools, "activate_deferred_groups", None)
            if callable(_activate_groups):
                _skill_tools: List[str] = []
                _allowed_for = getattr(self.skills, "allowed_tools_for", None)
                if activated_skill_names and callable(_allowed_for):
                    _skill_tools = list(_allowed_for(activated_skill_names) or [])
                _activate_groups(
                    session_id,
                    text=user_message.content or "",
                    tool_names=_skill_tools,
                )
        except Exception as _defer_err:  # noqa: BLE001 — fail-open
            logger.debug(
                "[ChatService] deferred tool-group activation skipped: %s",
                _defer_err,
            )

        # 3) 构建 LLM 工具 schema（循环外一次性快照，跨轮不变）
        llm_tools = self._build_llm_tools(span)

        # 4) ReAct 多轮循环（默认 max_iterations=1 → 单轮行为等价）
        final_response: Optional[Message] = None
        final_assistant_message_id: Optional[str] = None
        iterations = 0
        total_tool_call_count = 0
        # 单次 run 内已执行的 tool_call 累计数，跨轮共享
        # ``ToolPolicy.max_tool_calls_per_run`` 预算（否则每轮重置 → 预算失效）。
        total_executed = 0
        budget_exceeded = False

        while iterations < max_iterations:
            iterations += 1

            response = await self._chat_once(
                history=history,
                llm_tools=llm_tools,
                span=span,
                run=run,
                session_id=session_id,
            )

            if not response.tool_calls:
                # 终止条件 A：模型未发起工具调用 → 最终响应
                self._apply_skill_signals(
                    response=response,
                    session_id=session_id,
                    activation_block=activation_block,
                    span=span,
                    run=run,
                    total_tool_call_count=total_tool_call_count,
                )
                final_assistant_message_id = await self.storage.append_message(
                    session_id, response
                )
                self.events.emit(
                    "chat_response_completed",
                    {"session_id": session_id},
                )
                final_response = response
                break

            # 终止条件 B 检查：先落 assistant(tool_calls)，再落 tool 结果，
            # 保证历史顺序正确（OpenAI API 要求 assistant→tool 配对）。
            total_tool_call_count += len(response.tool_calls)
            self.metrics.histogram(
                _REACT_STEPS_METRIC,
                float(len(response.tool_calls)),
                {},
            )
            span.set_attribute("tool_calls.count", len(response.tool_calls))

            # 关键：先落 assistant（带 tool_calls），再落 tool 结果
            assistant_message_id = await self.storage.append_message(
                session_id, response
            )
            if final_assistant_message_id is None:
                final_assistant_message_id = assistant_message_id

            budget_exceeded, tool_messages = await self._execute_tool_calls_scoped(
                session_id,
                response.tool_calls,
                run,
                skill_allowed,
                already_called=total_executed,
            )
            for tm in tool_messages:
                await self.storage.append_message(session_id, tm)
            # 未超预算时全部 tool_call 均被执行 → 累加进 run 级预算
            if not budget_exceeded:
                total_executed += len(response.tool_calls)

            is_final = budget_exceeded or iterations >= max_iterations
            if is_final:
                self._apply_skill_signals(
                    response=response,
                    session_id=session_id,
                    activation_block=activation_block,
                    span=span,
                    run=run,
                    total_tool_call_count=total_tool_call_count,
                )
                self.events.emit(
                    "chat_response_completed",
                    {"session_id": session_id},
                )
                final_response = response
                break

            # 还有余量：重新读取历史作为下一轮上下文
            next_history = await self.storage.get_messages(
                session_id, limit=_DEFAULT_HISTORY_LIMIT
            )
            history = [Message(role=Role.SYSTEM, content=system_content)] + list(
                next_history
            )
            if extra_system_messages:
                history = list(history) + list(extra_system_messages)

        # safety: loop invariant violation (iterations == 0) — defensive
        if final_response is None:  # pragma: no cover - 理论不可达
            final_response = Message(role=Role.ASSISTANT, content="")

        # P2-b: 记录专家最近使用时间（best-effort，统计字段失败不影响对话）
        try:
            from backend.chat.specialist_binding import (
                resolve_bound_specialist,
                touch_specialist_usage,
            )

            touch_specialist_usage(resolve_bound_specialist(session_id))
        except Exception:  # noqa: BLE001
            logger.debug("touch_specialist_usage failed", exc_info=True)

        # 5.5) Repeated Pattern Signal (2026-09-14): 检测当前会话是否
        #      出现了同一工具签名的重复调用（>= 3 次）。命中则入队
        #      ``repeated_pattern`` review event, 由后台 worker 起草 skill.
        #      best-effort：异常仅 logger.debug, 不影响 chat 主路径.
        #      复用 history + 当前 response, 不额外查 DB.
        try:
            from backend.skills.repeated_pattern_signal import (
                detect_and_enqueue as _detect_repeated_pattern,
            )

            _detect_repeated_pattern(
                session_id=session_id,
                history_messages=[*history, final_response],
                span=span,
            )
        except Exception as exc:  # noqa: BLE001 - best-effort 契约
            logger.debug(f"Repeated pattern signal skipped: {exc}")

        # 6) 埋点：token 消耗（9 指标之一）— 仅在响应携带 usage 时记录
        # MetricPort 的 counter 只能 inc(1)；此处用 Counter 表示
        # "至少发生了一次 token 消耗" 的事件计数。精确的 token 总数
        # 在 LLM 客户端 / 适配器层独立记录（不在 P3.1 范围）。
        usage = getattr(final_response, "usage", None)
        if isinstance(usage, dict) and usage:
            model_label = str(usage.get("model", _DEFAULT_MODEL_LABEL))
            prompt_tokens = int(usage.get("prompt_tokens", 0) or 0)
            completion_tokens = int(usage.get("completion_tokens", 0) or 0)
            if prompt_tokens > 0:
                self.metrics.counter(
                    _TOKENS_CONSUMED_METRIC,
                    {"model": model_label, "kind": "prompt"},
                )
            if completion_tokens > 0:
                self.metrics.counter(
                    _TOKENS_CONSUMED_METRIC,
                    {"model": model_label, "kind": "completion"},
                )
            span.set_attribute("tokens.prompt", prompt_tokens)
            span.set_attribute("tokens.completion", completion_tokens)

        # 7) 提取并存储记忆 (Memory Integration)
        #    - lifecycle 装配时（win7 Task 6 / Gap A）：MemoryLifecycleManager
        #      .on_turn_complete 负责 auto_memory 门控 + 提取 + 持久化 + 逐条
        #      memory_written 事件；source_message_id 指向真实落库的消息 id。
        #    - 否则若 memory 暴露 is_auto_memory_enabled()：门控后走
        #      _extract_and_store_memory；门控关闭时 store/compress 均跳过。
        #    - 否则（legacy MemoryManager / MemoryAdapter 直连）：同步走
        #      _extract_and_store_memory，保留 memory_category / source_turn_id /
        #      source_message_id 可追溯字段（main 的后台提取队列
        #      MemoryExtractionQueue 仍由 legacy_routes 聊天路径使用）。
        if self.memory:
            if self._lifecycle is not None:
                try:
                    # M3-Task 4: 写入与召回同口径，归入会话专家的私有记忆层
                    from backend.chat.specialist_binding import resolve_bound_specialist

                    await self._lifecycle.on_turn_complete(
                        session_id,
                        [user_message, final_response],
                        source_message_id=(
                            final_assistant_message_id or user_message_id
                        ),
                        agent_id=resolve_bound_specialist(session_id),
                    )
                except Exception as e:  # noqa: BLE001 — never break the turn
                    logger.warning(f"on_turn_complete failed: {e}")
                    span.set_attribute("memory.store_error", str(e))
                await self._compress_working_memory(session_id, span)
            elif hasattr(self.memory, "is_auto_memory_enabled"):
                try:
                    auto_enabled = await self.memory.is_auto_memory_enabled()
                except Exception as e:  # noqa: BLE001 — fail-open
                    logger.warning(f"auto_memory gate read failed, defaulting True: {e}")
                    auto_enabled = True
                if not auto_enabled:
                    logger.debug("auto_memory disabled, skipping extraction")
                else:
                    try:
                        await self._extract_and_store_memory(
                            session_id=session_id,
                            user_message=user_message,
                            assistant_message=final_response,
                            user_message_id=user_message_id,
                            assistant_message_id=final_assistant_message_id,
                        )
                    except Exception as e:
                        logger.warning(f"Failed to store memory: {e}")
                        span.set_attribute("memory.store_error", str(e))
                    await self._compress_working_memory(session_id, span)
            else:
                # Legacy path: MemoryManager doesn't have lifecycle wrapper yet
                try:
                    await self._extract_and_store_memory(
                        session_id=session_id,
                        user_message=user_message,
                        assistant_message=final_response,
                        user_message_id=user_message_id,
                        assistant_message_id=final_assistant_message_id,
                    )
                except Exception as e:
                    logger.warning(f"Failed to store memory: {e}")
                    span.set_attribute("memory.store_error", str(e))
                # 8) 压缩工作记忆 (Memory Integration)
                await self._compress_working_memory(session_id, span)

            # 9) 标题自动生成：首轮对话后
            try:
                session_data = await self.storage.get_session(session_id)
                if session_data and _needs_title(session_data):
                    from backend.chat.title_generator import TitleGenerator

                    title = await TitleGenerator(self.llm).generate(
                        user_message.content or "", final_response.content or ""
                    )
                    attempts = int(session_data.get("title_attempts") or 0) + 1
                    await self.storage.update_session(
                        session_id, title=title, title_attempts=attempts
                    )
            except Exception as e:
                logger.warning(f"标题生成失败: {e}")

        run.emit(
            "run_end",
            session_id=session_id,
            status="tool_budget_exceeded" if budget_exceeded else "ok",
        )
        return [user_message, final_response], final_assistant_message_id

    # ------------------------------------------------------------------ #
    # 内部辅助：system prompt 组装 (WS-C P0-3 frozen snapshot)
    # ------------------------------------------------------------------ #

    def _build_static_system_prompt(self) -> str:
        """组装 system prompt 的静态段（身份 + agent 列表 + 图表工具说明）。

        返回内容**不包含**任何随 turn 变化的部分（如每轮检索的记忆上下文），
        因此可按 session 缓存为 frozen snapshot 跨 turn 复用，保证 LLM
        请求前缀稳定、提升 prefix cache 命中率。
        """
        from backend.agents.profiles import build_system_base

        system_content = build_system_base()
        # 2026-10-27 feat/zotero-llm-visible: list_tools() 只调一次，
        # drawio / zotero 两段注入共用同一份工具名快照（否则同一 turn 里
        # 会对注册表重复遍历，也违反 test_chat_service_snapshot 的
        # "list_tools 恰好调用一次" 断言）。
        tool_names: List[str] = []
        try:
            if self.tools:
                tool_names = [tool.name for tool in self.tools.list_tools()]
        except Exception:  # noqa: BLE001
            logger.debug("tool registry snapshot failed", exc_info=True)
        try:
            from backend.core.diagram_prompt import (
                DIAGRAM_TOOL_PROMPT,
                DRAWIO_TOOL_PREFIX,
            )

            # Check if diagram tools are available in the tool registry
            if any(name.startswith(DRAWIO_TOOL_PREFIX) for name in tool_names):
                system_content += DIAGRAM_TOOL_PROMPT
        except Exception:  # noqa: BLE001
            logger.debug("diagram tool prompt injection skipped", exc_info=True)
        try:
            from backend.core.zotero_prompt import (
                ZOTERO_TOOL_PREFIX,
                ZOTERO_TOOL_PROMPT,
            )

            # 2026-10-27 feat/zotero-llm-visible: 与上面 diagram 注入同模式。
            if any(name.startswith(ZOTERO_TOOL_PREFIX) for name in tool_names):
                system_content += ZOTERO_TOOL_PROMPT
        except Exception:  # noqa: BLE001
            logger.debug("zotero tool prompt injection skipped", exc_info=True)
        return system_content

    def _resolve_session_skill_allowlist(self, session_id: str) -> Optional[set]:
        """解析会话绑定专家的技能允许集（M1，spec §5.1/§5.2）。

        - 会话未绑定专家 / 绑定被禁用的专家 → ``None``（不受限）；
        - 绑定专家无 ``skills`` 配置且无私有技能 → ``None``（不受限）；
        - 否则 → adapter 的 owner 解析（公开技能按模式过滤 + 本人私有技能）。

        fail-closed（安全审查 HIGH）：已判定会话属于某个专家后，解析
        任何异常都返回空集（拒绝全部技能）—— 降级为 ``None`` 会把完整
        技能库放给该专家。主助手路径不受影响。
        """
        try:
            from backend.chat.specialist_binding import (
                PRIMARY_AGENT_ID,
                resolve_bound_specialist_strict,
            )

            agent_id = resolve_bound_specialist_strict(session_id)
        except Exception as exc:  # noqa: BLE001 — 无法判定归属 → 拒绝全部技能
            logger.warning("会话专家归属解析失败（拒绝全部技能）: %s", exc)
            return set()
        if agent_id == PRIMARY_AGENT_ID:
            return None
        try:
            from backend.data.agent_repo import AgentRepository

            row = AgentRepository().get(agent_id)
            patterns = (row or {}).get("skills") if row else None
            if self.skills is not None:
                resolve_agent = getattr(
                    self.skills, "resolve_agent_allowlist", None
                )
                if callable(resolve_agent):
                    return resolve_agent(patterns, agent_id)
            if not patterns:
                return None
            from backend.domain.skill_scope import resolve_skill_allowlist

            names = []
            if self.skills is not None:
                names = [spec.name for spec in self.skills.list_skills()]
            return resolve_skill_allowlist(patterns, names)
        except Exception as exc:  # noqa: BLE001 — 已知专家 + 解析失败 → 拒绝全部
            logger.warning("专家技能作用域解析失败（拒绝全部技能）: %s", exc)
            return set()

    def _apply_context_budget(self, system_content: str, query: str) -> str:
        """超出注入预算时按优先级截断（backend/chat/context_budget.py）；窗口未知 / 异常时原样返回。"""
        resolver = self._context_window_resolver
        if resolver is None:
            return system_content
        try:
            from backend.chat.context_budget import apply_context_budget

            new_content, _parts, _report = apply_context_budget(system_content, [], resolver(), query)
            return new_content
        except Exception as exc:  # noqa: BLE001 — 预算是增强逻辑
            logger.debug(f"context budget skipped: {exc}")
            return system_content

    def invalidate_session_snapshot(self, session_id: str) -> None:
        """丢弃指定 session 的 system prompt 静态段快照（下一轮重建）。

        WS-C P0-3 失效点：会话压缩完成后由 legacy_routes 的压缩落盘路径
        （``_persist_compaction``）经模块级 ``invalidate_session_snapshot()``
        路由到本方法——压缩只在 legacy_routes 触发（自动 / 手动），
        ChatService 自身无感知，故采用"模块级登记 + 广播失效"的最小改动
        方案。代价 = 每次压缩后首轮重建一次静态段，可忽略。

        对未知 / 不存在的 session_id 调用是安全的 no-op。
        """
        self._system_prompt_snapshots.pop(session_id, None)

    # ------------------------------------------------------------------ #
    # 内部辅助：记忆提取与存储 (Memory Integration)
    # ------------------------------------------------------------------ #

    async def _compress_working_memory(self, session_id: str, span: Any) -> None:
        """压缩工作记忆（best-effort，失败只记 warning + span 属性）。"""
        try:
            await self.memory.compress(session_id)
        except Exception as e:  # noqa: BLE001 — never break the turn
            logger.warning(f"Failed to compress working memory: {e}")
            span.set_attribute("memory.compress_error", str(e))

    async def _extract_and_store_memory(
        self,
        session_id: str,
        user_message: Message,
        assistant_message: Message,
        user_message_id: Optional[str] = None,
        assistant_message_id: Optional[str] = None,
        agent_id: Optional[str] = None,
    ) -> None:
        """从对话中提取关键信息并存入记忆系统

        使用 LLM 驱动的事实提取（MemoryExtractor），自动检测对话中的
        关键信息并存储到记忆系统。当 LLM 不可用时降级为关键词提取。

        Args:
            session_id: 会话 ID
            user_message: 用户消息
            assistant_message: 助手消息
            user_message_id: 已持久化的用户消息 id（Gap E，可追溯性）
            assistant_message_id: 已持久化的助手消息 id（Gap E，可追溯性）
            agent_id: M3-Task 4 新增；记忆写入归会话专家的私有层。缺省时
                按 ``resolve_bound_specialist(session_id)`` 自动解析。
        """
        if not self.memory:
            return

        # M3-Task 4: 缺省按会话绑定专家归属（fail-safe 回落 'primary'）
        if agent_id is None:
            from backend.chat.specialist_binding import resolve_bound_specialist

            agent_id = resolve_bound_specialist(session_id)

        from backend.memory.extractor import MemoryExtractor

        extractor = MemoryExtractor(llm_client=self.llm)
        # 去重已知事实（existing_facts 此前恒为空）+ 本轮工具环境观察。
        existing_facts = []
        recent_fn = getattr(self.memory, "recent_fact_contents", None)
        if callable(recent_fn):
            try:
                existing_facts = list(recent_fn() or [])
            except Exception as exc:  # noqa: BLE001 — 去重失败可容忍
                logger.debug(f"existing_facts 读取失败(忽略): {exc}")
        facts = await extractor.extract(
            user_message=user_message.content or "",
            # 剥离技能 nudge 后缀, 避免提示文本被提取为"记忆事实"（review LOW）
            assistant_message=(assistant_message.content or "").replace(
                SKILL_NUDGE_SUFFIX, ""
            ),
            existing_facts=existing_facts,
            tool_observations=_pop_env_observations(session_id),
        )

        for fact in facts:
            await self.memory.store(
                content=fact["content"],
                session_id=session_id,
                importance=fact.get("importance", 5),
                tags=fact.get("tags", ["conversation"]),
                # F4 — persist the extracted category + the producing turn so
                # the traceability columns get populated on the production
                # path (adapter.store → memorize → episodic.save).
                memory_category=fact.get("category", "project_fact"),
                source_turn_id=getattr(self, "_current_turn_id", None),
                # Gap E — point at the ACTUAL stored message so the Memory
                # page's click-to-trace (highlight_turn) can match Chat's
                # data-turn-id={message.id} instead of being a silent no-op.
                # Prefer the assistant reply; fall back to the user message.
                source_message_id=assistant_message_id or user_message_id,
                agent_id=agent_id,
            )

        if facts:
            logger.debug(f"Extracted {len(facts)} facts for session {session_id}")

    # ------------------------------------------------------------------ #
    # A4 Suspend-Resume：会话挂起 + 唤醒注册
    # ------------------------------------------------------------------ #

    async def sleep_for(
        self,
        session_id: str,
        seconds: float,
        *,
        note: str = "",
    ) -> Optional[Wake]:
        """挂起会话，``seconds`` 秒后由 WakeScheduler 唤醒。

        agent 在长轮询 / 等待外部副作用时调用：注册 TIMER wake 后让出
        执行权（配合 ``StreamRegistry.suspend``），空闲期间零上下文占用。

        Raises:
            ValueError: ``seconds`` 为负。
        """
        if seconds < 0:
            raise ValueError(f"seconds must be >= 0, got {seconds}")
        fire_at = to_utc_iso(
            datetime.now(timezone.utc) + timedelta(seconds=float(seconds))  # noqa: UP017
        )
        return await self._register_wake(
            Wake.create(session_id, WakeKind.TIMER, fire_at=fire_at, note=note)
        )

    async def sleep_until(
        self,
        session_id: str,
        when: Union[datetime, str],
        *,
        note: str = "",
    ) -> Optional[Wake]:
        """挂起会话，直到 ISO-8601 时间戳 ``when``（naive 时间按 UTC 解释）。

        过去的时间戳合法：wake 将在下一轮 scheduler tick 立即被消费。

        Raises:
            ValueError: 字符串无法解析为 ISO-8601。
            TypeError:  ``when`` 既不是 datetime 也不是 str。
        """
        if isinstance(when, str):
            try:
                when = datetime.fromisoformat(when)
            except ValueError:
                raise ValueError(f"invalid ISO-8601 timestamp: {when!r}")
        if not isinstance(when, datetime):
            raise TypeError(f"when must be datetime or ISO-8601 str, got {type(when)!r}")
        return await self._register_wake(
            Wake.create(session_id, WakeKind.TIMER, fire_at=to_utc_iso(when), note=note)
        )

    async def wake_on(
        self,
        session_id: str,
        job_id: str,
        *,
        note: str = "",
    ) -> Optional[Wake]:
        """挂起会话，直到后台任务 ``job_id`` 完成。

        任务退出路径调 ``WakeStore.complete_job(job_id)`` 把该 wake 标记
        为 DUE，下一轮 tick 恢复会话。

        Raises:
            ValueError: ``job_id`` 为空。
        """
        if not job_id or not str(job_id).strip():
            raise ValueError("job_id must be a non-empty string")
        return await self._register_wake(
            Wake.create(session_id, WakeKind.COMPLETION, job_id=str(job_id), note=note)
        )

    async def _register_wake(self, wake: Wake) -> Optional[Wake]:
        """落库 wake + 审计事件 + 计数。未装配 wake_store 时降级为 no-op。"""
        if self.wake_store is None:
            logger.warning(
                "wake_store 未装配，跳过唤醒注册（session=%s kind=%s）",
                wake.session_id,
                wake.kind.value,
            )
            return None
        self.wake_store.add_wake(wake)
        self.events.emit(
            "session_suspended",
            {
                "session_id": wake.session_id,
                "wake_id": wake.id,
                "kind": wake.kind.value,
            },
        )
        self.metrics.counter(_WAKES_CREATED_METRIC, {"kind": wake.kind.value})
        return wake

    # ------------------------------------------------------------------ #
    # 内部辅助：执行 tool_calls
    # ------------------------------------------------------------------ #

    def _build_llm_tools(self, span: Any) -> Optional[List[Dict[str, Any]]]:
        """把 ``ToolPort.list_tools()`` 翻译成 OpenAI function-calling schema。

        在 ReAct 循环外调用一次，跨轮不变。返回 ``None`` 表示无工具可用。
        """
        if not self.tools:
            logger.warning("[ChatService] self.tools is None!")
            return None
        tool_specs = self.tools.list_tools()
        logger.info(f"[ChatService] ToolPort.list_tools() returned {len(tool_specs)} tools")
        if not tool_specs:
            logger.warning("[ChatService] ToolPort.list_tools() returned empty list!")
            return None
        return [
            {
                "type": "function",
                "function": {
                    "name": ts.name,
                    "description": ts.description,
                    "parameters": ts.parameters,
                },
            }
            for ts in tool_specs
        ]

    async def _chat_once(
        self,
        history: List[Message],
        llm_tools: Optional[List[Dict[str, Any]]],
        span: Any,
        run: RunEventScope,
        session_id: str,
    ) -> Message:
        """单次 LLM 调用 + metrics + 空响应重试。

        被 ``_run_turn_inner`` 的 ReAct 循环调用，每次迭代一次。
        """
        self.metrics.counter(
            _LLM_CALLS_METRIC,
            {
                "model": _DEFAULT_MODEL_LABEL,
                "provider": "default",
                "outcome": "started",
            },
        )
        start = time.monotonic()
        try:
            response = await self.llm.chat(history, tools=llm_tools)
        except LLMError as exc:
            duration = time.monotonic() - start
            self.metrics.histogram(
                _LLM_CALL_DURATION_METRIC,
                duration,
                {"model": _DEFAULT_MODEL_LABEL},
            )
            self.metrics.counter(
                _LLM_CALLS_METRIC,
                {
                    "model": _DEFAULT_MODEL_LABEL,
                    "provider": "default",
                    "outcome": "error",
                },
            )
            self.events.emit(
                "llm_error",
                {"session_id": session_id, "type": exc.type.value},
            )
            self.metrics.counter(
                _ERRORS_METRIC,
                {"layer": "llm", "error_type": exc.type.value},
            )
            span.set_attribute("error", True)
            span.set_attribute("error.type", exc.type.value)
            run.emit("run_end", session_id=session_id, status="error", error_type=exc.type.value)
            raise

        duration = time.monotonic() - start
        self.metrics.histogram(
            _LLM_CALL_DURATION_METRIC,
            duration,
            {"model": _DEFAULT_MODEL_LABEL},
        )
        self.metrics.counter(
            _LLM_CALLS_METRIC,
            {
                "model": _DEFAULT_MODEL_LABEL,
                "provider": "default",
                "outcome": "success",
            },
        )
        span.set_attribute("llm.duration_ms", int(duration * 1000))
        span.set_attribute("response.has_tool_calls", bool(response.tool_calls))

        if (not response.tool_calls) and (not (response.content or "").strip()):
            retried = await self._retry_empty_response(history, llm_tools)
            if retried is not None:
                response = retried
                span.set_attribute("response.empty_retried", True)
        return response

    def _apply_skill_signals(
        self,
        response: Message,
        session_id: str,
        activation_block: str,
        span: Any,
        run: RunEventScope,
        *,
        total_tool_call_count: int,
    ) -> None:
        """技能 Nudge + Background Review 信号检测（best-effort）。

        在最终响应（不再继续迭代）上调用一次。
        ``total_tool_call_count`` 累计跨多轮的 tool_calls 数。
        """
        try:
            is_complex_turn = (
                total_tool_call_count >= SKILL_NUDGE_TOOL_CALL_THRESHOLD
                and not activation_block
            )
            should_enqueue_review = (
                total_tool_call_count >= REVIEW_ENQUEUE_TOOL_CALL_THRESHOLD
                and not activation_block
            )
            needs_screening = total_tool_call_count < SKILL_NUDGE_TOOL_CALL_THRESHOLD

            if response.content and is_complex_turn:
                response.content = (response.content or "") + SKILL_NUDGE_SUFFIX
                span.set_attribute("skills.nudge_applied", True)

            if should_enqueue_review:
                from backend.skills.review_queue import get_review_queue

                review_queue = get_review_queue()
                tool_calls_serialized = [
                    {"name": tc.name, "args": tc.args}
                    for tc in (response.tool_calls or [])
                ]
                review_queue.enqueue(
                    trigger_type="complex_turn",
                    session_id=session_id,
                    context={
                        "tool_calls": tool_calls_serialized,
                        "tool_call_count": total_tool_call_count,
                        "threshold": SKILL_NUDGE_TOOL_CALL_THRESHOLD,
                        "needs_screening": needs_screening,
                    },
                )
                span.set_attribute("review.complex_turn_enqueued", True)
        except Exception as exc:  # noqa: BLE001 - best-effort 契约
            logger.debug(f"Skill nudge / review signal skipped: {exc}")

    async def _retry_empty_response(
        self, history: List[Message], llm_tools: Optional[List[Dict[str, Any]]]
    ) -> Optional[Message]:
        """空响应重试：注入 system 提示后再试至多 N 次（Round 14）。

        重试上限读 SAGE_EMPTY_RESPONSE_MAX_RETRIES（切片 B：与 legacy 统一，
        默认 2，<=0 关闭守卫）。

        Returns:
            首个非空响应；重试耗尽仍为空 → None（调用方保留原空响应，
            行为退化为旧版，不 FAILED）。
        """
        retry_history = list(history) + [
            Message(role=Role.SYSTEM, content=EMPTY_RESPONSE_SYSTEM_PROMPT)
        ]
        max_retries = empty_response_max_retries()
        for attempt in range(max_retries):
            logger.warning("hex 空响应重试（第 %d/%d 次）", attempt + 1, max_retries)
            try:
                response = await self.llm.chat(retry_history, tools=llm_tools)
            except Exception as exc:  # noqa: BLE001 — 重试失败即放弃（保留原响应）
                logger.warning("hex 空响应重试失败: %s", exc)
                return None
            if (response.tool_calls) or (response.content or "").strip():
                return response
        return None

    async def _execute_tool_calls_scoped(
        self,
        session_id: str,
        tool_calls: List[ToolCall],
        run: RunEventScope,
        skill_allowed: Optional[set],
        *,
        already_called: int = 0,
    ) -> Tuple[bool, List[Message]]:
        """以本轮技能作用域执行 tool_calls（M1，spec §5.1）。

        hex 路径的 tools 适配器在进程内跨会话共享，构造期注入无法表达
        "本轮是哪个专家"；改为在执行期间把解析好的允许集写入 ContextVar，
        工具线程（``py_compat.to_thread`` 复制上下文）内的 ``SkillTool``
        读取后按专家作用域 fail-closed。

        ``already_called`` 透传到 ``_execute_tool_calls`` 用于 ReAct 跨轮预算
        累计（M2）。
        """
        from backend.tools.skill_tool import (
            reset_turn_skill_allowlist,
            set_turn_skill_allowlist,
        )

        token = set_turn_skill_allowlist(skill_allowed)
        try:
            return await self._execute_tool_calls(
                session_id, tool_calls, run, already_called=already_called
            )
        finally:
            reset_turn_skill_allowlist(token)

    async def _execute_tool_calls(
        self,
        session_id: str,
        tool_calls: List[ToolCall],
        run: RunEventScope,
        *,
        already_called: int = 0,
    ) -> Tuple[bool, List[Message]]:
        """执行模型返回的 tool_calls，依次 emit 事件 / 计数。

        PG2.9 简化：每个 tool_call 都立即执行（不并发）、执行结果
        作为 ``role=TOOL`` 消息构建但**不持久化**——由调用方
        ``_run_turn_inner`` 在 assistant 消息之后顺序落库，保证
        OpenAI API 要求的 assistant→tool 历史配对。

        M2 工具调用预算守卫：单次 run 内 tool_call **累计**超
        ``tool_policy.max_tool_calls_per_run`` 时停止执行。``already_called``
        传入本轮 run 此前已执行的次数，使多轮 ReAct 共享同一预算
        （否则每轮重置会让 8 轮 × 上限成为实际上限）。

        Returns:
            ``(budget_exceeded, tool_messages)`` —— ``tool_messages`` 为
            本次执行产生的 TOOL 消息（含权限拒绝 / 预算跳过的 synthetic
            消息），调用方负责按序 ``append_message`` 持久化。
        """
        # 实时解析：env > UI 设置 (OrchSettings) > 快照 policy。
        # 快照仍是默认值 → 查 UI 设置（UI 改大不重启即生效）；
        # 显式设定（测试传 3 或特殊路径传 0）→ 直接采纳，不被覆盖。
        policy_budget = self._tool_policy.max_tool_calls_per_run
        budget = (
            resolve_tool_call_budget(policy_budget)
            if policy_budget == DEFAULT_MAX_TOOL_CALLS_PER_RUN
            else policy_budget
        )
        called = already_called
        tool_messages: List[Message] = []
        for index, tc in enumerate(tool_calls):
            if called >= budget:
                # 预算用尽：剩余 tool_calls 不再执行；为它们生成 synthetic
                # TOOL 消息保持 assistant→tool 配对（历史有效性），随后 break。
                for skipped in tool_calls[index:]:
                    tool_messages.append(Message(
                        role=Role.TOOL,
                        content=(
                            "tool call not executed: run tool-call budget "
                            f"({budget}) exhausted"
                        ),
                        tool_call_id=skipped.id,
                    ))
                break
            self.events.emit(
                "tool_invoked",
                {"session_id": session_id, "tool": tc.name, "args": tc.args},
            )
            # 新 9 指标命名：成功/失败由 outcome 区分
            self.metrics.counter(
                _TOOL_INVOCATIONS_METRIC,
                {"tool": tc.name, "outcome": "started"},
            )
            # M3: 权限门禁——用 LanePermission.check 决定是否放行；
            # 被拒时不调底层 tools.execute，直接返回 permission_denied。
            target = _extract_action_target(tc.args)
            action = AgentAction(action_type=tc.name, target=target, parameters=dict(tc.args))
            decision = "allowed" if self._permission.check(action) else "denied"
            if decision == "denied":
                denial_text = (
                    f"permission_denied: action not permitted by "
                    f"{self._permission.preset.value} preset"
                )
                run.emit(
                    "tool_result",
                    session_id=session_id,
                    tool=tc.name,
                    success=False,
                    error=denial_text,
                    permission_decision="denied",
                    resolved_path=target,
                )
                self.metrics.counter(
                    _TOOL_INVOCATIONS_METRIC,
                    {"tool": tc.name, "outcome": "denied"},
                )
                # 为被拒的 tool_call 生成 synthetic TOOL 消息，保证
                # assistant(tool_calls) → tool 历史配对（OpenAI API 要求）。
                tool_messages.append(Message(
                    role=Role.TOOL,
                    content=denial_text,
                    tool_call_id=tc.id,
                ))
                called += 1
                continue
            result = await self.tools.execute(tc.name, tc.args)
            # 构建 TOOL 消息（不持久化，由调用方落库）
            tool_message = Message(
                role=Role.TOOL,
                content=(
                    result.output
                    if isinstance(result.output, str)
                    else json.dumps(result.output, ensure_ascii=False, default=str)
                )
                if result.success
                else (result.error or ""),
                tool_call_id=tc.id,
            )
            tool_messages.append(tool_message)
            called += 1
            # M1: 对称的 tool_result 事件（与 tool_invoked 成对，带 run_id + seq）
            run.emit(
                "tool_result",
                session_id=session_id,
                tool=tc.name,
                success=result.success,
                error=result.error if not result.success else None,
                permission_decision="allowed",
                resolved_path=target,
            )
            if not result.success:
                self.events.emit(
                    "tool_failed",
                    {
                        "session_id": session_id,
                        "tool": tc.name,
                        "error": result.error,
                    },
                )
                self.metrics.counter(
                    _TOOL_INVOCATIONS_METRIC,
                    {"tool": tc.name, "outcome": "error"},
                )
                self.metrics.counter(
                    _ERRORS_METRIC,
                    {"layer": "tool", "error_type": "tool_failed"},
                )
            else:
                self.metrics.counter(
                    _TOOL_INVOCATIONS_METRIC,
                    {"tool": tc.name, "outcome": "success"},
                )
        budget_exceeded = already_called + len(tool_calls) > budget
        return budget_exceeded, tool_messages


# --------------------------------------------------------------------------- #
# A16: Skill Auto-Activation（when_to_use 自动匹配注入）
# --------------------------------------------------------------------------- #


def _skill_activation_block(
    message: str,
    skills: Optional[SkillPort],
    allowed: Optional[set] = None,
) -> Tuple[str, List[Dict[str, Any]]]:
    """计算本轮用户消息自动激活的技能上下文块及激活技能列表。

    Args:
        message: 用户消息文本。
        skills: 技能适配器（InprocSkillAdapter 或 mock）。
        allowed: 专家技能允许集（M1，spec §5.1）。``None`` 表示不受限；
            非空集合时 auto_activate 仅匹配集合内的技能，fail-closed。

    结构性探测：仅当 skills adapter 实现 ``auto_activate(message)`` 扩展
    方法（``InprocSkillAdapter``）时生效；纯 ``SkillPort`` mock / 其他
    实现无此属性 → 返回空串和空列表。adapter 返回对象的 ``context_block`` 属性
    非字符串（含 mock 返回值）同样视为无激活。

    任何失败（adapter 抛错 / 返回类型异常）都降级为空串和空列表 —— 注入失败
    绝不能破坏对话轮次（与记忆上下文注入同语义）。

    Returns:
        ``(block, skills_list)`` —— block 为可追加到 system prompt 的文本
        （含前导换行），skills_list 为技能信息列表，每个元素形如
        ``{"name": str, "triggers_matched": List[str]}``（用于推送
        skill_activated 事件，调用方零翻译）。
    """
    if not message or skills is None:
        return "", []
    auto_activate = getattr(skills, "auto_activate", None)
    if not callable(auto_activate):
        return "", []
    try:
        # 专家技能作用域（M1）：allowed 非 None 时透传给 auto_activate
        if allowed is not None:
            result = auto_activate(message, allowed=allowed)
        else:
            result = auto_activate(message)
        block = getattr(result, "context_block", "")
        names = list(getattr(result, "names", ()))
        # matches 字段可能不存在（duck-type 兼容 _FakeActivationResult 等测试 mock）
        matches = getattr(result, "matches", {}) or {}
    except Exception as exc:
        logger.debug(f"A16 skill auto-activation skipped: {exc}")
        return "", []
    if not isinstance(names, list):
        return ("", [])
    # 构造事件载荷形状：每个技能带其命中的触发词列表
    skills_list: List[Dict[str, Any]] = []
    for name in names:
        matched = matches.get(name, ())
        skills_list.append({
            "name": name,
            "triggers_matched": list(matched) if matched else [],
        })
    return (f"\n\n{block}" if isinstance(block, str) and block else "", skills_list)


# --------------------------------------------------------------------------- #
# WS-C P0-2: 统一记忆写入路径（模块级，hex ChatService 与 legacy /chat/stream 共用）
# --------------------------------------------------------------------------- #


def _pop_env_observations(session_id: Optional[str]) -> str:
    """取走本轮工具观察到的环境事实（bash shell 降级提示等），无则空串。"""
    try:
        from backend.tools.env_probe import pop_observations

        return pop_observations(session_id)
    except Exception:  # noqa: BLE001 — 观察缺失不影响提取
        return ""


def _store_supports_kwarg(memory_port: Any, name: str) -> bool:
    """探测 ``memory_port.store`` 是否接受给定关键字参数。

    协议外扩展参数（``title`` 2026-11-17 / ``occurred_at`` M2 2026-12-20）
    在历史实现 / 测试替身上可能不存在，直接传会 TypeError 并让整轮提取
    静默失败。签名探测失败（C 扩展、动态方法等）时保守返回 False ——
    不传扩展参数只会损失一次透传，写入本身照常进行。
    """
    try:
        import inspect

        return name in inspect.signature(memory_port.store).parameters
    except (TypeError, ValueError):
        return False


def _store_supports_title(memory_port: Any) -> bool:
    """探测 ``memory_port.store`` 是否接受 ``title`` 参数。"""
    return _store_supports_kwarg(memory_port, "title")


#: 每会话每 24h 自动抽取写入上限；超出后本轮跳过（手动/用户显式写入不受限）。
MAX_AUTO_MEMORIES_PER_SESSION_PER_DAY = 40

_AUTO_MEMORY_QUOTA_WINDOW_MS = 24 * 3600 * 1000


async def extract_and_store_memory(
    memory_port: Optional[MemoryPort],
    extractor: Any,
    user_text: str,
    assistant_text: str,
    session_id: Optional[str],
    enabled: bool,
    tool_observations: str = "",
    agent_id: Optional[str] = None,
) -> int:
    """从一轮对话中提取原子事实并写入记忆系统（best-effort，绝不外抛）。

    WS-C P0-2：此前只有 hex ``ChatService.run_turn`` 触发 MemoryExtractor，
    legacy /chat/stream producer 不写记忆，导致一半对话数据不进记忆系统。
    本函数把提取 + 写入的核心逻辑抽成两条路径共用的唯一实现（legacy_routes
    在 assistant 消息落盘成功后调用，见 ``_extract_legacy_chat_memory``）。

    语义保证：
    - ``enabled=False``（autoMemory 关）或 ``memory_port is None`` → 立即返回 0；
    - extractor / store 的任何异常都在内部捕获并 ``logger.warning``，
      绝不外抛——记忆写入失败不得破坏对话轮次或流式响应。

    Args:
        memory_port:    MemoryPort 实现（如 MemoryAdapter）；None → 跳过。
        extractor:      MemoryExtractor 实例（持有各自的 LLM 客户端）。
        user_text:      用户消息文本。
        assistant_text: 助手回复文本。
        session_id:     关联会话 ID，原样透传给 ``memory_port.store``；可为 None。
        enabled:        autoMemory 开关；False → 跳过（返回 0）。
        agent_id:       M3-Task 4 新增；写入归该专家的私有层。None → 共享层。
            调用方（legacy 异步队列 / hex 路径）应按会话专家身份显式传入。

    Returns:
        实际写入记忆条数（失败 / 跳过时为 0）。
    """
    if not enabled or memory_port is None:
        return 0
    stored = 0
    # 对标 S2：写入台账（best-effort）。前端据此在气泡下方显示
    # "🧠 记住了：…" 并提供一键撤销；台账失败绝不影响写入主流程。
    try:
        from backend.memory.write_ledger import (
            KIND_MEMORY,
            KIND_PROFILE,
            get_write_ledger,
        )

        ledger = get_write_ledger()
    except Exception:  # noqa: BLE001 — 台账不可用不影响记忆写入
        ledger = None
        KIND_MEMORY = "memory"  # type: ignore[assignment]
        KIND_PROFILE = "profile"  # type: ignore[assignment]

    def _ledger_record(memory_id: Any, kind: str, fact: Dict[str, Any], memory_type: str) -> None:
        if ledger is None or not memory_id:
            return
        with contextlib.suppress(Exception):
            ledger.record(
                memory_id=str(memory_id),
                kind=kind,
                content=str(fact.get("content", "")),
                session_id=session_id,
                category=str(fact.get("category", "fact")),
                memory_type=memory_type,
            )

    try:
        # 去重已知事实：修复此前提取器恒收到"（无）"（existing_facts 未传）。
        existing_facts: List[str] = []
        recent_fn = (
            getattr(memory_port, "recent_fact_contents", None)
            if hasattr(type(memory_port), "recent_fact_contents")
            else None
        )
        if callable(recent_fn):
            try:
                existing_facts = list(recent_fn() or [])
            except Exception as exc:  # noqa: BLE001 — 去重失败可容忍
                logger.debug(f"existing_facts 读取失败(忽略): {exc}")
        facts = await extractor.extract(
            user_message=user_text or "",
            assistant_message=assistant_text or "",
            existing_facts=existing_facts,
            tool_observations=tool_observations,
        )
        # 2026-12-10 P0 写入准入：同批去重 + 单轮上限 + 会话日配额。
        # 配额按**剩余额度**夹紧单轮上限，避免 39/40 时仍整批写 8 条。
        facts = dedupe_facts(facts)
        if not facts:
            return 0
        allowed = MAX_FACTS_PER_TURN
        count_fn = (
            getattr(memory_port, "count_auto_memories_since", None)
            if hasattr(type(memory_port), "count_auto_memories_since")
            else None
        )
        if callable(count_fn) and session_id:
            try:
                from backend.memory.time_utils import now_ms

                written_today = int(
                    count_fn(session_id, now_ms() - _AUTO_MEMORY_QUOTA_WINDOW_MS)
                )
                remaining = MAX_AUTO_MEMORIES_PER_SESSION_PER_DAY - written_today
                if remaining <= 0:
                    logger.info(
                        "记忆抽取日配额已满 (session=%s, %d)，本轮跳过",
                        session_id,
                        written_today,
                    )
                    return 0
                allowed = min(allowed, remaining)
            except Exception as exc:  # noqa: BLE001 — 配额查询失败不阻断写入
                logger.debug(f"记忆抽取配额查询失败(忽略): {exc}")
        facts = facts[:allowed]
        # 用户画像类事实类别（extractor 产出）→ 路由到 store_profile。
        # environment（本机工具链事实）进画像后随 USER PROFILE 快照置顶注入，
        # 绕开 episodic recency/decay 限制（PR 环境记忆化）。
        # F4 new→old 分类兼容：extractor 输出 user_pref（新分类），路由需
        # 映射为 preference（UserProfileStore 接受的旧分类）。
        profile_categories = ("preference", "goal", "environment")
        # 结构性探测 store_profile（MemoryPort 协议外的扩展方法）:
        # 用**类级** hasattr（而非实例 getattr）—— 无 spec 的 Mock 在实例上
        # 会自动创建任意属性, 类级探测可避免误判为"已实现"（review MEDIUM）。
        store_profile = (
            getattr(memory_port, "store_profile", None)
            if hasattr(type(memory_port), "store_profile")
            else None
        )
        for fact in facts:
            category = fact.get("category", "project_fact")
            # 防御：extractor 新分类 (user_pref / project_fact / decision /
            # task_summary / cross_session_pattern) 与 UserProfileStore 接
            # 受的旧分类 (preference / goal / environment) 不一致。将 user_pref
            # 映射为 preference，让事实正确路由到画像库，避免画像库长期饥饿。
            # 同时兼容 LLM 仍输出旧分类 "fact" / "preference" 的情况（F4
            # normalize 双向防御），统一 remap 到 profile 可接受的词汇。
            if category in ("user_pref", "fact"):
                category = "preference"
                fact["category"] = category
            if category in profile_categories and callable(store_profile):
                pid = await store_profile(
                    content=fact["content"],
                    category=category,
                    importance=fact.get("importance", 5),
                    session_id=session_id,
                )
                if pid:
                    stored += 1
                    _ledger_record(pid, KIND_PROFILE, fact, "profile")
            else:
                # 2026-11-17 记忆详情化：title 是 MemoryPort.store 的协议外
                # 扩展参数。旧实现/测试替身没有该参数时直接传会 TypeError，
                # 被外层 except 吞掉后整轮提取静默失败（stored=0）。与
                # store_profile 同款探测思路：先看签名是否接受再透传。
                store_kwargs = {
                    "content": fact["content"],
                    "session_id": session_id,
                    "importance": fact.get("importance", 5),
                    "tags": fact.get("tags", ["conversation"]),
                    "agent_id": agent_id,
                }
                if _store_supports_title(memory_port):
                    store_kwargs["title"] = fact.get("title")
                # M2 时间双维：extractor 给出绝对发生日期（事件型事实）时透传
                if fact.get("occurred_at") is not None and _store_supports_kwarg(
                    memory_port, "occurred_at"
                ):
                    store_kwargs["occurred_at"] = fact.get("occurred_at")
                    store_kwargs["occurred_precision"] = fact.get(
                        "occurred_precision"
                    )
                # M3 事实视角（world/experience，按说话人判定）
                if fact.get("perspective") and _store_supports_kwarg(
                    memory_port, "perspective"
                ):
                    store_kwargs["perspective"] = fact.get("perspective")
                # M4 实体名（写入时链接实体图谱）
                if fact.get("entities") and _store_supports_kwarg(
                    memory_port, "entities"
                ):
                    store_kwargs["entities"] = fact.get("entities")
                # M4 后续批次：因果原因短语（写入时解析为 caused_by 边）
                if fact.get("caused_by") and _store_supports_kwarg(
                    memory_port, "caused_by"
                ):
                    store_kwargs["caused_by"] = fact.get("caused_by")
                mid = await memory_port.store(**store_kwargs)
                stored += 1
                _ledger_record(mid, KIND_MEMORY, fact, "auto")
        if stored:
            logger.debug(f"Extracted {stored} facts for session {session_id}")
    except Exception as e:
        logger.warning(f"Failed to extract/store memory: {e}")
    return stored


# --------------------------------------------------------------------------- #
# WS-C P0-3: frozen snapshot 失效广播（legacy_routes 压缩落点调用）
# --------------------------------------------------------------------------- #

# 存活 ChatService 实例的弱引用登记表：压缩只在 legacy_routes 发生,
# ChatService 自身无感知; legacy_routes 压缩落盘后调模块级
# invalidate_session_snapshot() 广播失效, 各实例下一轮 run_turn 重建快照。
_CHAT_SERVICE_REGISTRY: weakref.WeakSet[ChatService] = weakref.WeakSet()


def invalidate_session_snapshot(session_id: str) -> None:
    """广播失效：通知所有存活 ChatService 实例丢弃指定 session 的 prompt 快照。

    模块级入口，供 legacy_routes 的压缩落盘路径（``_persist_compaction``，
    自动 / 手动压缩的唯一落点）调用。未知 session 或无存活实例时是 no-op，
    任何实例侧异常不影响其他实例。
    """
    for service in list(_CHAT_SERVICE_REGISTRY):
        try:
            service.invalidate_session_snapshot(session_id)
        except Exception as e:  # 防御性：单实例失效失败不阻断其余实例
            logger.warning(f"Failed to invalidate snapshot for session {session_id}: {e}")


def _extract_action_target(args: dict) -> str:
    """从工具参数中提取 ``LanePermission`` 关心的 target。

    read/write/delete_file → ``path``；execute/shell → ``command``；其他 → 第一个 str 值。
    """
    if not args:
        return ""
    for key in ("path", "command", "cmd", "url"):
        val = args.get(key)
        if isinstance(val, str):
            return val
    # 退而求其次：第一个字符串值
    for v in args.values():
        if isinstance(v, str):
            return v
    return ""

