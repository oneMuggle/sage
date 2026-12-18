"""``SubagentEventSink`` — 子代理内部事件的投影转发器（live-events P0）。

背景：``SubagentRunner`` 消费子 ``run_loop`` 时原本只收集 done/failed，
中间事件（工具调用/结果/审批）全部丢弃 —— 用户只能被动等待任务级
task_status 迁移，点开 Drawer 也没有子代理内部事件（task.step.* 协议
有定义无生产者）。本模块把子 run_loop 事件**投影**到既有双通道：

- 聊天流（``entry_queue``）：轻量镜像 ``subagent_event`` 事件，供任务树
  行内实时步骤 / 聊天内联面板渲染；审批请求另发一条带子代理上下文的
  ``permission_request`` 镜像（修复审批黑洞）。
- canonical RunEvent 流（``EventHub``）：``task.step.started/completed/failed``
  与 ``task.approval_requested``，供 Drawer 的 EventTimeline、快照
  （snapshot_store 已消费 task.step.*）与 observe_subagents 消费。

设计约束：
- **投影而非全量转发** —— 子代理 reasoning/content **不进聊天镜像**
  （token 与 UI 双重噪声），P2-Q 起改为节流合并为 canonical
  ``task.step.output_delta``（300ms/2KB、边界 flush、32KB 与事件数双预算）；
  结果只带截断预览；每子任务事件预算封顶（防事件洪流），
  超预算后静默丢弃（审批/提问转发不受预算限制 —— 安全通道不能被挤掉）。
- sink 永不抛错：任何异常降级为 debug 日志（观测绝不能杀死执行）。
"""

from __future__ import annotations

import contextlib
import logging
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set

from backend.core.legacy.agent_state import AgentEvent, AgentState
from backend.domain.orch_events import (
    ControlEventType,
    RunEvent,
    StepEventType,
    TaskEventType,
    WaitReason,
    make_event,
)
from backend.orchestration.subagent_messaging import (
    MAX_REPORTS_PER_TASK,
    REPORT_TOOL_NAME,
    normalize_report,
)
from backend.services.permission_gate import summarize_tool_args

logger = logging.getLogger(__name__)


def _mono() -> float:
    """单调时钟包装（P2-Q：输出节流计时；测试可 patch，避免全局 patch time）。"""
    return time.monotonic()

#: 每子任务转发的最大事件数（防事件洪流）。审批/提问转发不受此限制。
MAX_EVENTS_PER_SUBTASK = 200

#: 工具结果预览截断长度（聊天镜像）。
MAX_RESULT_PREVIEW_CHARS = 200

#: canonical step 事件 payload 里的结果预览截断长度。
MAX_STEP_PREVIEW_CHARS = 500

#: 任务树行内 live 步骤文案截断长度。
MAX_LIVE_LINE_CHARS = 120

#: 子代理事件阶段（聊天镜像 ``phase`` 字段取值）
PHASE_TOOL_CALL = "tool_call"
PHASE_TOOL_RESULT = "tool_result"
PHASE_APPROVAL_REQUESTED = "approval_requested"
PHASE_APPROVAL_RESOLVED = "approval_resolved"
PHASE_QUESTION = "question"
PHASE_FAILED = "failed"
#: 2026-11-01: 子代理动态迭代预算自动延长（镜像到任务树 live 步骤）。
PHASE_BUDGET_EXTENDED = "budget_extended"
#: P2-S（2026-12-16）：子代理 report 工具汇报（子→父运行中消息）。
PHASE_REPORT = "report"

#: P2-Q（2026-12-15）：子代理输出流式化 —— CONTENT_DELTA / REASONING_DELTA
#: 按流种类缓冲，300ms 或 2KB（先到为准）合并发布一条 ``task.step.output_delta``；
#: 任何非增量状态（ACTING/OBSERVING/STEP_DONE/DONE/FAILED 等边界）前 flush。
OUTPUT_FLUSH_INTERVAL_S = 0.3
OUTPUT_FLUSH_CHARS = 2000
#: 每子任务累计发射的 output_delta 字符上限（防事件洪流 / orch_events 膨胀）。
MAX_OUTPUT_DELTA_CHARS = 32_000
#: 每子任务 output_delta 事件数硬上限（慢速小增量流兜底：即使每块都单独
#: flush 也不会产生超过该数量的持久化事件）。
MAX_OUTPUT_DELTA_EVENTS = 200


class SubagentEventSink:
    """单个子任务的异步事件投影器（``await sink(evt: AgentEvent)``）。

    由 ``ChatDispatcher._run_subagent_impl`` 每子任务构造一次，注入
    ``SubagentRunner``；后者在消费子 run_loop 时逐事件 await 本对象。

    Args:
        emit_chat: 聊天流入队回调（dispatcher 提供，内部 put_nowait + 降级）。
        publish_event: canonical RunEvent 发布回调（EventHub.publish 或
            ``None`` = canonical 通道未装配，仅镜像聊天流）。
        note_approval: 审批请求登记回调（request_id → dispatcher 待决表），
            供 ``/permissions/{id}/answer`` 路由回填 resolved 事件。
    """

    def __init__(
        self,
        *,
        run_id: str,
        task_id: str,
        entity_task_id: str,
        agent_id: str,
        goal: str,
        parent_tool_call_id: Optional[str] = None,
        emit_chat: Callable[[Dict[str, Any]], None],
        publish_event: Optional[Callable[[RunEvent], Awaitable[None]]] = None,
        note_approval: Optional[Callable[[str], None]] = None,
        # P2-S：子代理 report 汇报回调（report dict, tool_call_id）——
        # dispatcher 用于记账 + conductor 系统通知；None = 不回调（老调用方兼容）。
        note_report: Optional[Callable[[Dict[str, Any], str], None]] = None,
        # P2-U：审批通道可投递性（租约 deliverable）与非 GUI 结局收口回调
        # （consume_approval(request_id) -> 仍在待决表则 True 并弹出）。
        approval_deliverable: Optional[Callable[[], bool]] = None,
        consume_approval: Optional[Callable[[str], bool]] = None,
        # 2026-12-18：停滞分级 tracker（dispatcher 注入；None = 不跟踪）。
        stall_tracker: Optional[Any] = None,
        max_events: int = MAX_EVENTS_PER_SUBTASK,
    ) -> None:
        self._run_id = run_id
        self._task_id = task_id
        self._entity_task_id = entity_task_id
        self._agent_id = agent_id
        self._goal = goal
        self._parent_tool_call_id = parent_tool_call_id
        self._emit_chat = emit_chat
        self._publish_event = publish_event
        self._note_approval = note_approval
        self._note_report = note_report
        self._approval_deliverable = approval_deliverable
        self._consume_approval = consume_approval
        self._stall_tracker = stall_tracker
        # P2-U：已发 permission_request 但尚未观测到 GUI 回填的 request_id
        # （下一事件到达时若仍待决 → 非 GUI 结局，补发 approval_resolved）。
        self._pending_approval_ids: List[str] = []
        self._budget = max_events
        # tool_call_id → {"name", "started", "arguments"}：observing 时算 duration；
        # P2-S：report 工具从 arguments 取结构化汇报（结果文本可能只序列化 output）。
        self._in_flight: Dict[str, Dict[str, Any]] = {}
        # P2-S：已投影的 report tool_call_id（幂等：同一调用只投影一次）；
        # 独立计数兜底空 tool_call_id（上限判断不依赖集合大小）。
        self._reported_tool_calls: Set[str] = set()
        self._reports_projected: int = 0
        # 2026-12-06：已发布 task.waiting_input（子代理提问）—— 下一个非提问
        # 事件视为恢复，补发 task.started(resumed_from=waiting_input)。
        self._awaiting_input: bool = False
        # P2-Q: 输出流式化缓冲 —— stream("content"/"reasoning") → 待合并片段。
        self._out_buffers: Dict[str, List[str]] = {}
        self._out_pending_chars: Dict[str, int] = {}
        self._out_iterations: Dict[str, int] = {}
        self._last_output_flush: float = 0.0
        self._output_chars_emitted: int = 0
        self._output_events_emitted: int = 0

    async def __call__(self, evt: AgentEvent) -> None:
        # 2026-12-18：停滞分级 —— 任一子事件即进度活动（含被降噪的 delta/heartbeat）。
        if self._stall_tracker is not None:
            with contextlib.suppress(Exception):  # 观测绝不杀死执行
                self._stall_tracker.touch()
        try:
            await self._project(evt)
        except Exception as exc:  # noqa: BLE001 — 观测绝不杀死执行
            logger.debug("subagent 事件投影失败 task=%s: %s", self._task_id, exc)
        finally:
            self._sync_stall_state()

    def note_approval_resolved(self, request_id: str) -> None:
        """2026-12-18：审批已应答（路由回调）→ 清待决 + 结束等待态并刷新时钟。"""
        with contextlib.suppress(Exception):  # 观测绝不杀死执行
            self._pending_approval_ids = [
                x for x in self._pending_approval_ids if x != request_id
            ]
            if self._stall_tracker is not None:
                self._stall_tracker.touch()
            self._sync_stall_state()

    def _sync_stall_state(self) -> None:
        """把当前子代理阶段同步给停滞 tracker（in-tool / 等待用户挂起）。"""
        if self._stall_tracker is None:
            return
        with contextlib.suppress(Exception):  # 观测绝不杀死执行
            self._stall_tracker.set_state(
                in_tool=bool(self._in_flight),
                waiting=bool(self._pending_approval_ids) or self._awaiting_input,
            )

    # ------------------------------------------------------------------
    # 投影主路径
    # ------------------------------------------------------------------

    async def _project(self, evt: AgentEvent) -> None:
        state = evt.state
        # P2-U：上一 permission_request 之后出现后续事件 —— 若 GUI 路径未
        # 回填（no_channel/lease_released/timeout/interrupted 等非 GUI 结局），
        # 先补发 approval_resolved + 恢复任务态，再投影本事件。
        await self._settle_pending_approvals()
        if self._awaiting_input and state is not AgentState.ASK_USER_QUESTION:
            # 子代理恢复（任何后续活动，含被降噪的 thinking/content 流）。
            await self._publish_resume_from_question()
        # P2-Q: 文本/思考增量 → 合并缓冲，节流发布 task.step.output_delta；
        # 非增量事件（边界）进入前先 flush 尾块，保证顺序：文本 → 工具调用/结果。
        if state is AgentState.CONTENT_DELTA and evt.content:
            await self._queue_output("content", evt.content, evt.iteration)
            return
        if state is AgentState.REASONING_DELTA and evt.reasoning:
            await self._queue_output("reasoning", evt.reasoning, evt.iteration)
            return
        await self._flush_output()
        if state is AgentState.ACTING and evt.tool_call is not None:
            await self._on_tool_call(evt)
        elif state is AgentState.OBSERVING and evt.tool_result is not None:
            await self._on_tool_result(evt)
        elif state is AgentState.PERMISSION_REQUEST and evt.permission_request:
            await self._on_permission_request(evt)
        elif state is AgentState.ASK_USER_QUESTION and evt.user_question:
            await self._on_question(evt)
        elif state is AgentState.ITERATION_CHECKPOINT:
            await self._on_budget_checkpoint(evt)
        elif state is AgentState.FAILED:
            await self._on_failed(evt)
        # THINKING / REASONING / DONE：不转发（降噪；文本经 output_delta 流式）。

    # -- 工具调用开始 --------------------------------------------------

    async def _on_tool_call(self, evt: AgentEvent) -> None:
        tc = evt.tool_call
        assert tc is not None
        args_summary = summarize_tool_args(tc.arguments)
        self._in_flight[tc.id] = {
            "name": tc.name,
            "started": time.monotonic(),
            "arguments": tc.arguments,
        }
        self._emit_mirror(self._mirror(
            phase=PHASE_TOOL_CALL,
            iteration=evt.iteration,
            tool_name=tc.name,
            args_summary=args_summary,
            tool_call_id=tc.id,
            live_step=_live_line(tc.name, args_summary),
        ))
        await self._publish(
            StepEventType.STEP_STARTED.value,
            _entity_step(self._entity_task_id, self._agent_id,
                         step_id=f"tool-{tc.id}", name=tc.name),
            {
                "step_id": f"tool-{tc.id}",
                "step_name": tc.name,
                "kind": "tool_call",
                "args_summary": args_summary,
                "tool_call_id": tc.id,
                "iteration": evt.iteration,
            },
        )

    # -- 工具结果 ------------------------------------------------------

    async def _on_tool_result(self, evt: AgentEvent) -> None:
        tr = evt.tool_result
        assert tr is not None
        meta = self._in_flight.pop(tr.tool_call_id, None)
        tool_name = (meta or {}).get("name")
        duration_ms = None
        if meta is not None:
            duration_ms = int((time.monotonic() - meta["started"]) * 1000)
        preview = (tr.content or "")[:MAX_RESULT_PREVIEW_CHARS]
        self._emit_mirror(self._mirror(
            phase=PHASE_TOOL_RESULT,
            iteration=evt.iteration,
            tool_name=tool_name,
            preview=preview,
            is_error=tr.is_error,
            tool_call_id=tr.tool_call_id,
            duration_ms=duration_ms,
            live_step=_live_line(tool_name or "tool",
                                 preview or ("错误" if tr.is_error else "完成")),
        ))
        await self._publish(
            StepEventType.STEP_FAILED.value if tr.is_error
            else StepEventType.STEP_COMPLETED.value,
            _entity_step(self._entity_task_id, self._agent_id,
                         step_id=f"tool-{tr.tool_call_id}", name=tool_name),
            {
                "step_id": f"tool-{tr.tool_call_id}",
                "step_name": tool_name,
                "preview": (tr.content or "")[:MAX_STEP_PREVIEW_CHARS],
                "is_error": tr.is_error,
                "tool_call_id": tr.tool_call_id,
                "duration_ms": duration_ms,
            },
        )
        # C2（2026-12-05）：运行期工具事实 → run 级账本，供同 run 后续任务
        # 复用（scope=run_id 隔离并发 run）。失败全吞，绝不影响执行。
        try:
            from backend.orchestration.scout_fact_pipeline import (
                ingest_runtime_tool_facts,
            )

            ingest_runtime_tool_facts(
                self._run_id, tool_name or "", tr.content or ""
            )
        except Exception as exc:  # noqa: BLE001 — 事实回写不阻塞执行
            logger.debug(
                "runtime fact ingest 失败 task=%s: %s", self._task_id, exc
            )
        # P2-S：子代理 report 工具结果 → canonical task.reported + 父代理回调。
        if tool_name == REPORT_TOOL_NAME and not tr.is_error:
            await self._on_report_result(evt, meta, tr)

    # -- P2-S：report 汇报（子→父运行中消息） ---------------------------

    async def _on_report_result(
        self,
        evt: AgentEvent,
        meta: Optional[Dict[str, Any]],
        tr: Any,
    ) -> None:
        """``report`` 工具 observing → canonical ``task.reported`` + 回调。

        结构化载荷优先取 tool_call arguments（ACTING 时缓存）—— 结果文本
        可能只序列化 ``output``（summary 纯串）；解析失败降级用结果文本。
        同一 ``tool_call_id`` 只投影一次（幂等）。
        """
        tool_call_id = tr.tool_call_id or ""
        if tool_call_id and tool_call_id in self._reported_tool_calls:
            return
        # L2：与 dispatcher 记账上限同口径 —— 超出 MAX_REPORTS_PER_TASK 后
        # 不再发布 task.reported（canonical/聚合/快照语义一致）。
        if self._reports_projected >= MAX_REPORTS_PER_TASK:
            return
        report: Optional[Dict[str, Any]] = None
        if meta is not None:
            report = normalize_report(meta.get("arguments"))
        if report is None:
            report = normalize_report(tr.content or "")
        if report is None:
            return
        self._reports_projected += 1
        if tool_call_id:
            self._reported_tool_calls.add(tool_call_id)
        self._emit_mirror(self._mirror(
            phase=PHASE_REPORT,
            iteration=evt.iteration,
            preview=report["summary"][:MAX_RESULT_PREVIEW_CHARS],
            tool_call_id=tool_call_id or None,
            live_step=f"📣 汇报: {report['summary'][:80]}",
        ))
        await self._publish(
            TaskEventType.TASK_REPORTED.value,
            {"task_id": self._entity_task_id, "agent_id": self._agent_id},
            {
                "summary": report["summary"],
                "status": report["status"],
                "files_changed": report["files_changed"],
                "issues": report["issues"],
                "tool_call_id": tool_call_id,
                "iteration": evt.iteration,
            },
        )
        if self._note_report is not None:
            try:
                self._note_report(report, tool_call_id)
            except Exception as exc:  # noqa: BLE001 — 记账失败不影响执行
                logger.debug(
                    "report 回调失败 task=%s: %s", self._task_id, exc
                )

    # -- 审批请求（修复审批黑洞） ---------------------------------------

    async def _on_permission_request(self, evt: AgentEvent) -> None:
        req = evt.permission_request or {}
        request_id = str(req.get("request_id", ""))
        # P2-U：通道不可投递（租约 deliverable=False → gate 将立即 no_channel）
        # —— 不发等待审批镜像/状态/通知/待决登记，避免 UI 停留在「等待审批」。
        if self._approval_deliverable is not None:
            try:
                deliverable = bool(self._approval_deliverable())
            except Exception:  # noqa: BLE001 — 探测失败按可投递（旧行为）
                deliverable = True
            if not deliverable:
                return
        # 审批镜像不受事件预算限制 —— 安全通道不能被挤掉。
        self._emit_chat({
            "state": "permission_request",
            "iteration": evt.iteration,
            "agent_id": self._agent_id,
            "permission_request": {
                **req,
                "subagent": self._subagent_ctx(),
            },
        })
        self._emit_mirror(self._mirror(
            phase=PHASE_APPROVAL_REQUESTED,
            iteration=evt.iteration,
            tool_name=req.get("tool_name"),
            live_step=f"⏳ 等待审批: {req.get('tool_name', 'tool')}",
        ))
        if request_id and self._note_approval is not None:
            self._note_approval(request_id)
        if request_id and self._consume_approval is not None:
            self._pending_approval_ids.append(request_id)
        await self._publish(
            ControlEventType.TASK_APPROVAL_REQUESTED.value,
            _entity_step(self._entity_task_id, self._agent_id),
            {
                "request_id": request_id,
                "tool_name": req.get("tool_name"),
                "risk": req.get("risk"),
                "message": req.get("message"),
            },
        )
        # 任务态投影：快照/reducer 的 waiting_approval 徽章（resolver 以
        # task.started 恢复 running）。
        await self._publish(
            "task.waiting_approval",
            _entity_step(self._entity_task_id, self._agent_id),
            {
                "reason": "awaiting_subagent_approval",
                "wait_reason": WaitReason.APPROVAL.value,
                "request_id": request_id,
            },
        )
        self._notify_awaiting_approval(request_id)

    async def _settle_pending_approvals(self) -> None:
        """P2-U：非 GUI 结局审批收口（等待态残留修复）。

        子代理后续事件到达时，若上一 permission_request 仍在 dispatcher 待决
        表（consume_approval 返回 True）—— 说明 GUI 路径未回填（no_channel /
        lease_released / timeout / interrupted / default-deny）—— 补发
        approval_resolved(approved=False) + task.started(resumed_from=
        waiting_approval) 恢复任务态，避免快照停留在 waiting_approval。
        GUI 路径已由 resolve_approval 弹出 → consume 返回 False 不重复投影。
        """
        if not self._pending_approval_ids or self._consume_approval is None:
            return
        pending = list(self._pending_approval_ids)
        self._pending_approval_ids.clear()
        for request_id in pending:
            try:
                still_pending = bool(self._consume_approval(request_id))
            except Exception:  # noqa: BLE001 — 观测回调异常忽略
                still_pending = False
            if not still_pending:
                continue
            await self._emit_non_gui_approval_resolved(request_id)

    async def _emit_non_gui_approval_resolved(self, request_id: str) -> None:
        """非 GUI 结局审批收口：镜像 + canonical resolved + 恢复任务态。"""
        self._emit_mirror(self._mirror(
            phase=PHASE_APPROVAL_RESOLVED,
            tool_name=None,
            live_step="✗ 审批未送达/已撤销，按拒绝处理",
            approved=False,
        ))
        await self._publish(
            ControlEventType.TASK_APPROVAL_RESOLVED.value,
            _entity_step(self._entity_task_id, self._agent_id),
            {
                "request_id": request_id,
                "approved": False,
                "reason": "approval_not_delivered",
            },
        )
        await self._publish(
            "task.started",
            _entity_step(self._entity_task_id, self._agent_id),
            {"resumed_from": "waiting_approval"},
        )

    async def emit_task_stalled(self, verdict_payload: Dict[str, Any]) -> None:
        """2026-12-18：发布停滞提醒（后台退避路径）：canonical task.stalled + run 告警。"""
        from backend.orchestration.stall_guard import emit_stalled_event

        await emit_stalled_event(
            self._publish,
            _entity_step(self._entity_task_id, self._agent_id),
            self._run_id,
            self._entity_task_id,
            verdict_payload,
        )

    def _notify_awaiting_approval(self, request_id: str) -> None:
        """推"子代理任务等待审批"系统通知（M4.3a）。

        审批是**人在等**的时刻 —— 与 run 终态同一条通知通道，点击可深链
        到该任务。``session_id`` 由 ``orch_runs`` 反查（子代理 sink 不持有
        会话上下文）。通知失败只记日志，不影响审批流程。
        """
        try:
            from backend.services.orch_run_notifications import (
                push_run_notification,
                resolve_session_id,
            )

            push_run_notification(
                self._run_id,
                "awaiting_approval",
                session_id=resolve_session_id(self._run_id) or None,
                task_id=self._entity_task_id,
                body=f"请求 {request_id}" if request_id else "",
            )
        except Exception as exc:  # noqa: BLE001 — 通知降级不影响审批
            logger.debug("审批等待通知失败 (%s): %s", self._run_id, exc)

    # -- 子代理提问 ----------------------------------------------------

    async def _on_question(self, evt: AgentEvent) -> None:
        question = evt.user_question or {}
        self._emit_chat({
            "state": "ask_user_question",
            "iteration": evt.iteration,
            "agent_id": self._agent_id,
            "user_question": {
                **question,
                "subagent": self._subagent_ctx(),
            },
        })
        self._emit_mirror(self._mirror(
            phase=PHASE_QUESTION,
            iteration=evt.iteration,
            live_step=f"❓ 向用户提问: {str(question.get('question', ''))[:80]}",
        ))
        # 2026-12-06：canonical 通道补齐等待态 —— snapshot_store / laneBoardStore /
        # EventTimeline 均已有 task.waiting_input 消费端，此前只有聊天镜像。
        self._awaiting_input = True
        await self._publish(
            TaskEventType.TASK_WAITING_INPUT.value,
            _entity_step(self._entity_task_id, self._agent_id),
            {
                "reason": "awaiting_user_answer",
                "wait_reason": WaitReason.QUESTIONNAIRE.value,
                "question": str(question.get("question", ""))[:MAX_STEP_PREVIEW_CHARS],
            },
        )

    async def _publish_resume_from_question(self) -> None:
        """子代理从提问恢复 → 补发 task.started（与审批恢复对称）。"""
        self._awaiting_input = False
        await self._publish(
            TaskEventType.TASK_STARTED.value,
            _entity_step(self._entity_task_id, self._agent_id),
            {"resumed_from": "waiting_input"},
        )

    # -- 失败 ----------------------------------------------------------

    async def _on_failed(self, evt: AgentEvent) -> None:
        error = evt.error or "unknown error"
        self._emit_mirror(self._mirror(
            phase=PHASE_FAILED,
            iteration=evt.iteration,
            preview=error[:MAX_RESULT_PREVIEW_CHARS],
            is_error=True,
            live_step=f"✗ 失败: {error[:80]}",
        ))
        await self._publish(
            StepEventType.STEP_FAILED.value,
            _entity_step(self._entity_task_id, self._agent_id),
            {"error": error[:MAX_STEP_PREVIEW_CHARS]},
        )

    # -- 动态迭代预算延长（2026-11-01） --------------------------------

    async def _on_budget_checkpoint(self, evt: AgentEvent) -> None:
        info = evt.budget_info or {}
        previous = info.get("previous_budget")
        next_budget = info.get("next_budget")
        extensions = info.get("extensions")
        self._emit_mirror(self._mirror(
            phase=PHASE_BUDGET_EXTENDED,
            iteration=evt.iteration,
            live_step=(
                f"⏫ 迭代预算 {previous}→{next_budget}"
                f"（第 {extensions} 次自动延长）"
            ),
            budget_info=info,
        ))

    # -- 审批解决（由 dispatcher.resolve_approval 复用） ----------------

    async def emit_approval_resolved(self, request_id: str, approved: bool) -> None:
        self._emit_mirror(self._mirror(
            phase=PHASE_APPROVAL_RESOLVED,
            tool_name=None,
            live_step=("✓ 已批准，继续执行" if approved else "✗ 已拒绝"),
            approved=approved,
        ))
        await self._publish(
            ControlEventType.TASK_APPROVAL_RESOLVED.value,
            _entity_step(self._entity_task_id, self._agent_id),
            {"request_id": request_id, "approved": approved},
        )
        # P2-U（评审 LOW）：无论批准或拒绝都恢复任务态 —— 此前仅 approved
        # 发 task.started，GUI 拒绝后快照停留在 waiting_approval 直到终态。
        await self._publish(
            "task.started",
            _entity_step(self._entity_task_id, self._agent_id),
            {"resumed_from": "waiting_approval"},
        )

    # ------------------------------------------------------------------
    # P2-Q: 输出流式化（content/reasoning 增量 → task.step.output_delta）
    # ------------------------------------------------------------------

    async def _queue_output(self, stream: str, text: str, iteration: int) -> None:
        """缓冲一段输出增量；达阈值（2KB）或间隔（300ms）后合并发布。

        ``publish_event is None``（合成 run，如 ``agent`` 工具）直接 noop；
        累计发射字符达 ``MAX_OUTPUT_DELTA_CHARS`` 后静默停发（预算封顶）。
        """
        if self._publish_event is None:
            return
        if (
            self._output_chars_emitted >= MAX_OUTPUT_DELTA_CHARS
            or self._output_events_emitted >= MAX_OUTPUT_DELTA_EVENTS
        ):
            return
        buf = self._out_buffers.setdefault(stream, [])
        buf.append(text)
        self._out_pending_chars[stream] = (
            self._out_pending_chars.get(stream, 0) + len(text)
        )
        self._out_iterations[stream] = iteration
        # 间隔阈值只在有增量到达时检查（无定时器）：上游停顿期间缓冲尾块
        # 不丢 —— 任何非增量（边界）事件进入 _project 时都会先 flush。
        now = _mono()
        if (
            self._out_pending_chars[stream] >= OUTPUT_FLUSH_CHARS
            or (now - self._last_output_flush) >= OUTPUT_FLUSH_INTERVAL_S
        ):
            await self._flush_output()

    async def _flush_output(self) -> None:
        """把两路输出缓冲各自合并为一条 ``task.step.output_delta`` 发布。

        entity 仅带 ``task_id/agent_id``（无 step_id）：laneBoard 步骤时间线
        忽略、snapshot 只推进 last_event_seq、runControlStore 不改任务状态。
        """
        if self._publish_event is None:
            return
        emitted_any = False
        for stream in ("reasoning", "content"):
            buf = self._out_buffers.get(stream)
            if not buf:
                continue
            text = "".join(buf)
            buf.clear()
            self._out_pending_chars[stream] = 0
            if self._output_events_emitted >= MAX_OUTPUT_DELTA_EVENTS:
                continue
            remaining = MAX_OUTPUT_DELTA_CHARS - self._output_chars_emitted
            if remaining <= 0:
                continue
            if len(text) > remaining:
                text = text[:remaining]
            if not text:
                continue
            self._output_chars_emitted += len(text)
            self._output_events_emitted += 1
            emitted_any = True
            await self._publish(
                StepEventType.STEP_OUTPUT_DELTA.value,
                {"task_id": self._entity_task_id, "agent_id": self._agent_id},
                {
                    "stream": stream,
                    "delta": text,
                    "iteration": self._out_iterations.get(stream, 0),
                },
            )
        if emitted_any:
            self._last_output_flush = _mono()

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------

    def _emit_mirror(self, event: Optional[Dict[str, Any]]) -> None:
        """镜像入队前的统一防御：预算耗尽时 _mirror 返回 None,不外发。"""
        if event is not None:
            self._emit_chat(event)

    def _mirror(self, *, phase: str, iteration: int = 0, live_step: str = "",
                tool_name: Optional[str] = None, args_summary: Optional[str] = None,
                preview: Optional[str] = None, is_error: bool = False,
                approved: Optional[bool] = None,
                tool_call_id: Optional[str] = None,
                duration_ms: Optional[int] = None,
                budget_info: Optional[Dict[str, Any]] = None,
                ) -> Optional[Dict[str, Any]]:
        """构造聊天流 ``subagent_event`` 镜像；预算耗尽返回 None（丢弃）。"""
        if self._budget <= 0:
            return None
        self._budget -= 1
        event: Dict[str, Any] = {
            "state": "subagent_event",
            "run_id": self._run_id,
            "task_id": self._task_id,
            "agent_id": self._agent_id,
            "goal": self._goal,
            "parent_tool_call_id": self._parent_tool_call_id,
            "phase": phase,
            "iteration": iteration,
            "live_step": live_step,
            "ts": int(time.time() * 1000),
        }
        if tool_name is not None:
            event["tool_name"] = tool_name
        if args_summary is not None:
            event["args_summary"] = args_summary
        if preview is not None:
            event["preview"] = preview
        if is_error:
            event["is_error"] = True
        if approved is not None:
            event["approved"] = approved
        if tool_call_id is not None:
            event["tool_call_id"] = tool_call_id
        if duration_ms is not None:
            event["duration_ms"] = duration_ms
        if budget_info is not None:
            event["budget_info"] = budget_info
        return event

    def _subagent_ctx(self) -> Dict[str, Any]:
        return {
            "run_id": self._run_id,
            "task_id": self._task_id,
            "agent_id": self._agent_id,
            "goal": self._goal,
        }

    async def _publish(self, event_type: str, entity: Dict[str, Any],
                       payload: Dict[str, Any]) -> None:
        """canonical 事件发布；未装配/失败全吞降级（时间线尽力而为）。"""
        if self._publish_event is None:
            return
        event = make_event(
            run_id=self._run_id,
            seq=0,  # EventHub 统一分配 run 内单调 seq
            event_type=event_type,
            producer="subagent-runner",
            entity=entity,
            payload=payload,
        )
        try:
            await self._publish_event(event)
        except Exception as exc:  # noqa: BLE001 — 观测尽力而为
            logger.debug("canonical 事件发布失败 task=%s: %s", self._task_id, exc)


def _entity_step(lane_task_id: str, agent_id: str,
                 step_id: Optional[str] = None,
                 name: Optional[str] = None) -> Dict[str, Any]:
    """构造 canonical 事件 entity（task_id 用 lane 层 ``task-<id>`` 键）。"""
    entity: Dict[str, Any] = {"task_id": lane_task_id, "agent_id": agent_id}
    if step_id is not None:
        entity["step_id"] = step_id
    if name is not None:
        entity["step_name"] = name
    return entity


def _live_line(tool_name: str, detail: str) -> str:
    """任务树行内实时步骤文案（截断防刷屏）。"""
    line = f"🔧 {tool_name} {detail}".strip()
    return line[:MAX_LIVE_LINE_CHARS]


__all__ = [
    "SubagentEventSink",
    "MAX_EVENTS_PER_SUBTASK",
    "MAX_RESULT_PREVIEW_CHARS",
    "MAX_STEP_PREVIEW_CHARS",
    "MAX_LIVE_LINE_CHARS",
    "OUTPUT_FLUSH_INTERVAL_S",
    "OUTPUT_FLUSH_CHARS",
    "MAX_OUTPUT_DELTA_CHARS",
    "PHASE_TOOL_CALL",
    "PHASE_TOOL_RESULT",
    "PHASE_APPROVAL_REQUESTED",
    "PHASE_APPROVAL_RESOLVED",
    "PHASE_QUESTION",
    "PHASE_FAILED",
    "PHASE_BUDGET_EXTENDED",
    "PHASE_REPORT",
]
