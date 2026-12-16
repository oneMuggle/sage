"""P2-U 评审修复回归：审批租约等待期收口 / sink 收口 / 快照严格校验 / run 重置。"""

from __future__ import annotations

import asyncio

import pytest

from backend.core.legacy.agent_state import (
    AgentEvent,
    AgentState,
    ToolCallRequest,
)
from backend.orchestration.chat_dispatcher import ChatDispatcher, ChatTaskState
from backend.orchestration.subagent_events import (
    PHASE_APPROVAL_REQUESTED,
    PHASE_APPROVAL_RESOLVED,
    SubagentEventSink,
)
from backend.services.permission_gate import (
    ApprovalAnswer,
    ApprovalGate,
    ApprovalNotifyLease,
    ApprovalRequest,
)
from backend.tools.permission_snapshot import PermissionSnapshot
from backend.tools.permissions import PermissionMode, PermissionRule

pytestmark = pytest.mark.unit


def _rule(pattern: str, decision: str) -> PermissionRule:
    return PermissionRule(tool_pattern=pattern, decision=decision)


def _make_req() -> ApprovalRequest:
    return ApprovalRequest.create(
        tool_name="bash",
        args={"command": "ls"},
        risk="safe",
        message="需要确认",
    )


class _Queue:
    def __init__(self) -> None:
        self.items = []

    def put_nowait(self, item) -> None:
        self.items.append(item)


def _make_dispatcher(stream_id: str = "s-perm-guard") -> ChatDispatcher:
    return ChatDispatcher(
        stream_id=stream_id,
        entry_queue=_Queue(),
        run_id="orch-p2u-guard-1",
    )


# ---------------------------------------------------------------------------
# HIGH-1：审批等待期间中断/取消/流结束的即时收口
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_agent_approval_interrupted_when_interrupt_event_fires(monkeypatch):
    from backend.core.legacy import agent as agent_mod
    from backend.core.legacy.agent import SageAgent

    gate = ApprovalGate()
    monkeypatch.setattr(agent_mod, "get_permission_gate", lambda: gate)
    agent = SageAgent()
    agent.approval_lease = ApprovalNotifyLease("run:t3", lambda: True)
    agent._interrupt_event = asyncio.Event()  # noqa: SLF001

    task = asyncio.create_task(
        agent._await_approval_answer(_make_req())  # noqa: SLF001
    )
    await asyncio.sleep(0.02)
    agent._interrupt_event.set()  # noqa: SLF001
    answer = await asyncio.wait_for(task, timeout=1)

    assert answer.approved is False
    assert answer.answered_by == "interrupted"
    assert gate.pending() == []
    assert agent.approval_lease.pending_count() == 0


@pytest.mark.asyncio()
async def test_agent_approval_interrupted_immediately_when_already_set(monkeypatch):
    from backend.core.legacy import agent as agent_mod
    from backend.core.legacy.agent import SageAgent

    gate = ApprovalGate()
    monkeypatch.setattr(agent_mod, "get_permission_gate", lambda: gate)
    agent = SageAgent()
    agent._interrupt_event = asyncio.Event()  # noqa: SLF001
    agent._interrupt_event.set()  # noqa: SLF001

    answer = await asyncio.wait_for(
        agent._await_approval_answer(_make_req()), timeout=1
    )  # noqa: SLF001
    assert answer.approved is False
    assert answer.answered_by == "interrupted"
    assert gate.pending() == []


@pytest.mark.asyncio()
async def test_dispatcher_cancel_releases_active_approval_leases():
    d = _make_dispatcher()
    lease = ApprovalNotifyLease("orch-p2u-guard-1:t1", lambda: True)
    d._active_approval_leases["t1"] = lease  # noqa: SLF001

    assert d.cancel() is True

    assert lease.active is False
    assert d._active_approval_leases == {}  # noqa: SLF001


@pytest.mark.asyncio()
async def test_dispatcher_cancel_releases_pending_approval_future():
    """取消 run → 挂起审批 future 立即以 lease_released 收口（不空挂）。"""
    gate = ApprovalGate()
    d = _make_dispatcher()
    lease = ApprovalNotifyLease("orch-p2u-guard-1:t1", lambda: True)
    d._active_approval_leases["t1"] = lease  # noqa: SLF001
    req = _make_req()
    task = asyncio.create_task(gate.request(req, timeout=5, lease=lease))
    await asyncio.sleep(0.02)

    d.cancel()
    answer = await asyncio.wait_for(task, timeout=1)

    assert answer.approved is False
    assert answer.answered_by == "lease_released"


def test_dispatcher_cancel_task_releases_only_target_lease():
    d = _make_dispatcher()
    d._states["t1"] = ChatTaskState(
        task_id="t1", agent_id="researcher", goal="g", status="running"
    )
    d._task_skip_events["t1"] = asyncio.Event()
    lease1 = ApprovalNotifyLease("orch-p2u-guard-1:t1", lambda: True)
    lease2 = ApprovalNotifyLease("orch-p2u-guard-1:t2", lambda: True)
    d._active_approval_leases["t1"] = lease1  # noqa: SLF001
    d._active_approval_leases["t2"] = lease2  # noqa: SLF001

    assert d.cancel_task("t1") is True

    assert lease1.active is False
    assert lease2.active is True
    assert "t1" not in d._active_approval_leases  # noqa: SLF001


# ---------------------------------------------------------------------------
# MEDIUM-3：非 GUI 审批结局的 sink 收口
# ---------------------------------------------------------------------------


def _sink_parts():
    mirror = []
    noted = []
    events = []

    async def _publish(ev) -> None:
        events.append(ev)

    return mirror, noted, events, _publish


@pytest.mark.asyncio()
async def test_sink_skips_permission_request_when_not_deliverable():
    """通道不可投递：不发等待审批镜像/状态/通知/待决登记（no_channel 即时拒）。"""
    mirror, noted, events, publish = _sink_parts()
    sink = SubagentEventSink(
        run_id="r1",
        task_id="t1",
        entity_task_id="t1",
        agent_id="researcher",
        goal="g",
        emit_chat=mirror.append,
        publish_event=publish,
        note_approval=noted.append,
        approval_deliverable=lambda: False,
        consume_approval=lambda rid: False,
    )

    await sink(AgentEvent(
        state=AgentState.PERMISSION_REQUEST,
        iteration=1,
        permission_request={"request_id": "req-1", "tool_name": "bash"},
    ))

    assert noted == []
    assert not any(
        m.get("phase") == PHASE_APPROVAL_REQUESTED for m in mirror
    )
    assert events == []


@pytest.mark.asyncio()
async def test_sink_settles_pending_approval_as_resolved_on_next_event():
    """非 GUI 结局（no_channel/lease_released/timeout）：下一事件到达时补发
    approval_resolved + task.started 恢复任务态。"""
    mirror, noted, events, publish = _sink_parts()
    pending = {"req-1": True}

    def _consume(request_id: str) -> bool:
        return pending.pop(request_id, None) is not None

    sink = SubagentEventSink(
        run_id="r1",
        task_id="t1",
        entity_task_id="t1",
        agent_id="researcher",
        goal="g",
        emit_chat=mirror.append,
        publish_event=publish,
        note_approval=noted.append,
        approval_deliverable=lambda: True,
        consume_approval=_consume,
    )

    await sink(AgentEvent(
        state=AgentState.PERMISSION_REQUEST,
        iteration=1,
        permission_request={"request_id": "req-1", "tool_name": "bash"},
    ))
    assert noted == ["req-1"]
    assert any(
        m.get("phase") == PHASE_APPROVAL_REQUESTED for m in mirror
    )
    events.clear()

    await sink(AgentEvent(
        state=AgentState.ACTING,
        iteration=2,
        tool_call=ToolCallRequest(
            id="tc-1", name="bash", arguments={"command": "ls"}
        ),
    ))

    types = [e.event_type for e in events]
    assert "task.approval_resolved" in types
    resolved = next(
        e for e in events if e.event_type == "task.approval_resolved"
    )
    assert resolved.payload["request_id"] == "req-1"
    assert resolved.payload["approved"] is False
    resumed = [
        e for e in events
        if e.event_type == "task.started"
        and e.payload.get("resumed_from") == "waiting_approval"
    ]
    assert len(resumed) == 1
    resolved_mirrors = [
        m for m in mirror if m.get("phase") == PHASE_APPROVAL_RESOLVED
    ]
    assert resolved_mirrors
    assert resolved_mirrors[-1]["approved"] is False


@pytest.mark.asyncio()
async def test_sink_does_not_duplicate_gui_resolved_approval():
    """GUI 路径已回填（consume 返回 False）→ 不重复补发 resolved/task.started。"""
    mirror, _noted, events, publish = _sink_parts()
    sink = SubagentEventSink(
        run_id="r1",
        task_id="t1",
        entity_task_id="t1",
        agent_id="researcher",
        goal="g",
        emit_chat=mirror.append,
        publish_event=publish,
        consume_approval=lambda rid: False,  # GUI 已弹出
    )

    await sink(AgentEvent(
        state=AgentState.PERMISSION_REQUEST,
        iteration=1,
        permission_request={"request_id": "req-gui", "tool_name": "bash"},
    ))
    events.clear()

    await sink(AgentEvent(
        state=AgentState.ACTING,
        iteration=2,
        tool_call=ToolCallRequest(
            id="tc-1", name="bash", arguments={"command": "ls"}
        ),
    ))

    types = [e.event_type for e in events]
    assert "task.approval_resolved" not in types
    assert "task.started" not in types


# ---------------------------------------------------------------------------
# LOW-6 严格快照校验 / LOW-5 run 级重置
# ---------------------------------------------------------------------------


def test_snapshot_rejects_corrupt_serialized_data():
    with pytest.raises(ValueError, match="invalid permission snapshot mode"):
        PermissionSnapshot.from_dict({"mode": "bogus"})
    with pytest.raises(ValueError, match="rules must be a list"):
        PermissionSnapshot.from_dict(
            {"mode": "workspace_write", "rules": "not-a-list"}
        )
    with pytest.raises(ValueError, match="rule requires string"):
        PermissionSnapshot.from_dict(
            {"mode": "workspace_write", "rules": [{"bad": 1}]}
        )
    with pytest.raises(ValueError, match="allowed_tools must be"):
        PermissionSnapshot.from_dict(
            {"mode": "workspace_write", "allowed_tools": "read_file"}
        )
    with pytest.raises(ValueError, match="bogus"):
        PermissionSnapshot(mode="bogus")
    with pytest.raises(TypeError):
        PermissionSnapshot(
            mode=PermissionMode.READ_ONLY, allowed_tools="read_file"
        )


def test_agent_reset_permission_snapshot_for_run():
    from backend.core.legacy.agent import SageAgent

    agent = SageAgent()
    snap = PermissionSnapshot(
        mode=PermissionMode.WORKSPACE_WRITE, source="test", captured_at=1
    )
    agent._permission_snapshot = snap  # noqa: SLF001
    agent._reset_permission_snapshot_for_run()  # noqa: SLF001
    assert agent._permission_snapshot is None  # noqa: SLF001

    # 子代理注入快照：重置不清（run 起点保留注入快照）
    injected = PermissionSnapshot(
        mode=PermissionMode.READ_ONLY, source="tightened", captured_at=2
    )
    agent.injected_permission_snapshot = injected
    agent._permission_snapshot = injected  # noqa: SLF001
    agent._reset_permission_snapshot_for_run()  # noqa: SLF001
    assert agent._permission_snapshot is injected  # noqa: SLF001
    # 确认 _rule 辅助未被误删（lint/使用一致性）
    assert _rule("*", "deny").decision == "deny"


def test_dispatcher_pending_approval_consume_and_drop():
    d = _make_dispatcher()
    d._pending_approvals["req-1"] = "t1"  # noqa: SLF001
    d._pending_approvals["req-2"] = "t2"  # noqa: SLF001

    assert d._consume_pending_approval("req-1") is True  # noqa: SLF001
    assert d._consume_pending_approval("req-1") is False  # noqa: SLF001
    d._drop_task_pending_approvals("t2")  # noqa: SLF001
    assert d._pending_approvals == {}  # noqa: SLF001


# ---------------------------------------------------------------------------
# 复核轮 HIGH 回归：外层取消清理 / 中断优先 / 中断不执行工具 / 审计 / 探测穿透
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_outer_cancel_cleans_gate_pending_and_lease(monkeypatch):
    """复核 HIGH：外层任务取消时 wait_task 一并取消 → 闸口 pending 与租约绑定清理。"""
    from backend.core.legacy import agent as agent_mod
    from backend.core.legacy.agent import SageAgent

    gate = ApprovalGate()
    monkeypatch.setattr(agent_mod, "get_permission_gate", lambda: gate)
    agent = SageAgent()
    lease = ApprovalNotifyLease("run:t7", lambda: True)
    agent.approval_lease = lease
    agent._interrupt_event = asyncio.Event()  # noqa: SLF001

    outer = asyncio.create_task(
        agent._await_approval_answer(_make_req())  # noqa: SLF001
    )
    await asyncio.sleep(0.02)
    assert len(gate.pending()) == 1
    assert lease.pending_count() == 1

    outer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await outer
    await asyncio.sleep(0)

    assert gate.pending() == []
    assert lease.pending_count() == 0


@pytest.mark.asyncio()
async def test_interrupt_wins_over_simultaneous_approval(monkeypatch):
    """复核 HIGH：中断与批准同轮完成 → 中断优先（丢弃批准结果）。"""
    from backend.core.legacy import agent as agent_mod
    from backend.core.legacy.agent import SageAgent

    class _BothDoneGate:
        def __init__(self) -> None:
            self.finish = asyncio.Event()

        async def request(self, req, timeout=None, lease=None):
            await self.finish.wait()
            return ApprovalAnswer(
                approved=True, remember=False, answered_by="gui"
            )

    gate = _BothDoneGate()
    monkeypatch.setattr(agent_mod, "get_permission_gate", lambda: gate)
    agent = SageAgent()
    agent._interrupt_event = asyncio.Event()  # noqa: SLF001

    task = asyncio.create_task(
        agent._await_approval_answer(_make_req())  # noqa: SLF001
    )
    await asyncio.sleep(0.02)
    # 同轮置位中断与批准完成
    agent._interrupt_event.set()  # noqa: SLF001
    gate.finish.set()

    answer = await asyncio.wait_for(task, timeout=1)
    assert answer.approved is False
    assert answer.answered_by == "interrupted"


@pytest.mark.asyncio()
async def test_interrupt_set_skips_tool_execution():
    """复核 HIGH：中断已置位时工具不执行（此前仍 await 执行）。"""
    from backend.core.legacy.agent import SageAgent

    called = {"executed": False}

    class _AsyncTool:
        async def execute_async(self, **kwargs):
            called["executed"] = True
            return "ran"

    agent = SageAgent()
    agent._interrupt_event = asyncio.Event()  # noqa: SLF001
    agent._interrupt_event.set()  # noqa: SLF001

    cancelled, result = await agent._await_tool_execution(  # noqa: SLF001
        _AsyncTool(), "dispatch_subagents", {"tasks": []}
    )
    assert cancelled is True
    assert result is None
    assert called["executed"] is False


@pytest.mark.asyncio()
async def test_gate_cancellation_records_interrupted_decision(monkeypatch):
    """复核 LOW：等待被取消时也写审计（answered_by=interrupted）。"""
    gate = ApprovalGate()
    recorded = []
    monkeypatch.setattr(
        gate,
        "_record_decision",
        lambda req, ans, ms: recorded.append(ans),
    )
    lease = ApprovalNotifyLease("run:t8", lambda: True)
    task = asyncio.create_task(
        gate.request(_make_req(), timeout=5, lease=lease)
    )
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(recorded) == 1
    assert recorded[0].approved is False
    assert recorded[0].answered_by == "interrupted"
    assert lease.pending_count() == 0


def test_kwarg_probe_penetrates_magicmock_side_effect():
    """复核 MEDIUM：MagicMock(side_effect=narrow) 不误判接受 lease kwarg。"""
    from unittest.mock import MagicMock

    from backend.core.legacy.agent import SageAgent

    def _narrow(req, timeout=None):
        return None

    def _wide(req, timeout=None, lease=None):
        return None

    assert (
        SageAgent._callable_accepts_kwarg(  # noqa: SLF001
            MagicMock(side_effect=_narrow), "lease"
        )
        is False
    )
    assert (
        SageAgent._callable_accepts_kwarg(  # noqa: SLF001
            MagicMock(side_effect=_wide), "lease"
        )
        is True
    )


def test_snapshot_rules_strict_edges():
    """复核 LOW：falsy 非 list / 字符串规则容器同样严格拒绝。"""
    with pytest.raises(ValueError, match="rules must be a list"):
        PermissionSnapshot.from_dict(
            {"mode": "workspace_write", "rules": ""}
        )
    with pytest.raises(ValueError, match="rules must be a list"):
        PermissionSnapshot.from_dict(
            {"mode": "workspace_write", "rules": {}}
        )
    with pytest.raises(TypeError):
        PermissionSnapshot(mode=PermissionMode.READ_ONLY, rules="abc")
    with pytest.raises(TypeError):
        PermissionSnapshot(mode=PermissionMode.READ_ONLY, rules=["x"])
