"""停滞分级接线单测（2026-12-18）：sink tracker 状态同步 / emit_task_stalled / dispatcher 看门狗。"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import pytest

from backend.core.legacy.agent_state import (
    AgentEvent,
    AgentState,
    ToolCallRequest,
    ToolCallResult,
)
from backend.orchestration.chat_dispatcher import ChatDispatcher
from backend.orchestration.orch_settings import OrchSettings
from backend.orchestration.stall_guard import (
    ENV_BACKOFF,
    ENV_GUARD,
    ENV_IDLE_S,
    ENV_IN_TOOL_S,
    ENV_MAX_REMINDERS,
    ENV_POLL_S,
    StallConfig,
    StallTracker,
)
from backend.orchestration.subagent_events import SubagentEventSink
from backend.tests.unit.test_chat_dispatcher import (
    _collect_task_status_events,
    _make_queue,
    _patch_subagents,
)

pytestmark = pytest.mark.unit


class _Clock:
    def __init__(self, t: float = 100.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class _RecordingPublisher:
    def __init__(self) -> None:
        self.events: List[Any] = []

    async def __call__(self, event: Any) -> None:
        self.events.append(event)

    @property
    def types(self) -> List[str]:
        return [e.event_type for e in self.events]


@pytest.fixture(autouse=True)
def _clean_notification_queue():
    from backend.services.orch_run_notifications import get_orch_run_notification_queue

    queue = get_orch_run_notification_queue()
    queue.drain()
    yield
    queue.drain()


def _drain_notifications() -> List[Dict[str, Any]]:
    from backend.services.orch_run_notifications import get_orch_run_notification_queue

    return get_orch_run_notification_queue().drain()


def _make_sink(tracker=None, publisher=None, consume_approval=None):
    mirror: List[Dict[str, Any]] = []
    sink = SubagentEventSink(
        run_id="orch-stall",
        task_id="t1",
        entity_task_id="t1",
        agent_id="researcher",
        goal="卡住的任务",
        emit_chat=mirror.append,
        publish_event=publisher,
        consume_approval=consume_approval,
        stall_tracker=tracker,
    )
    return sink, mirror


@pytest.mark.asyncio()
async def test_sink_tracker_tracks_progress_and_tool_state():
    clock = _Clock()
    tracker = StallTracker(StallConfig(), now_fn=clock)
    sink, _ = _make_sink(tracker)

    await sink(
        AgentEvent(
            state=AgentState.ACTING,
            iteration=1,
            agent_id="researcher",
            tool_call=ToolCallRequest(id="c1", name="bash", arguments={}),
        )
    )
    assert tracker.in_tool is True

    clock.advance(50.0)
    await sink(
        AgentEvent(
            state=AgentState.CONTENT_DELTA,
            iteration=1,
            agent_id="researcher",
            content="增量文本",
        )
    )
    assert tracker.in_tool is True
    assert tracker.last_progress_at == 150.0

    await sink(
        AgentEvent(
            state=AgentState.OBSERVING,
            iteration=1,
            agent_id="researcher",
            tool_result=ToolCallResult(tool_call_id="c1", content="ok"),
        )
    )
    assert tracker.in_tool is False
    assert tracker.waiting is False


@pytest.mark.asyncio()
async def test_sink_tracker_waiting_on_approval_and_question():
    tracker = StallTracker(StallConfig())
    sink, _ = _make_sink(tracker, consume_approval=lambda _rid: False)

    await sink(
        AgentEvent(
            state=AgentState.PERMISSION_REQUEST,
            iteration=1,
            agent_id="researcher",
            permission_request={
                "request_id": "r1",
                "tool_name": "bash",
                "risk": "high",
                "message": "执行危险命令",
            },
        )
    )
    assert tracker.waiting is True

    # 下一事件（审批解决后恢复）清等待态
    await sink(
        AgentEvent(
            state=AgentState.CONTENT_DELTA,
            iteration=1,
            agent_id="researcher",
            content="继续",
        )
    )
    assert tracker.waiting is False

    await sink(
        AgentEvent(
            state=AgentState.ASK_USER_QUESTION,
            iteration=1,
            agent_id="researcher",
            user_question={"question": "选哪个?"},
        )
    )
    assert tracker.waiting is True
    await sink(
        AgentEvent(
            state=AgentState.CONTENT_DELTA,
            iteration=2,
            agent_id="researcher",
            content="用户已回答",
        )
    )
    assert tracker.waiting is False


@pytest.mark.asyncio()
async def test_emit_task_stalled_publishes_event_and_notification():
    publisher = _RecordingPublisher()
    sink, _ = _make_sink(publisher=publisher)
    payload = {
        "tier": "idle",
        "quiet_s": 455,
        "threshold_s": 450,
        "ordinal": 1,
        "max_reminders": 3,
    }
    await sink.emit_task_stalled(payload)

    assert publisher.types == ["task.stalled"]
    event = publisher.events[0]
    assert event.entity["task_id"] == "t1"
    assert event.payload["tier"] == "idle"
    assert event.payload["action"] == "remind"
    assert event.payload["quiet_s"] == 455
    assert "等待模型" in event.payload["summary"]

    notifications = [n for n in _drain_notifications() if n["kind"] == "orch_run_stalled"]
    assert notifications
    assert "编排任务停滞" in notifications[0]["title"]
    assert "等待模型" in notifications[0]["body"]
    assert notifications[0]["task_id"] == "t1"


def test_notification_queue_maps_stalled_status():
    from backend.services.orch_run_notifications import get_orch_run_notification_queue

    queue = get_orch_run_notification_queue()
    queue.push("orch-1", "stalled", task_id="t1")
    items = queue.drain()
    assert items[0]["kind"] == "orch_run_stalled"
    assert "编排任务停滞" in items[0]["title"]


@pytest.mark.asyncio()
async def test_sink_note_approval_resolved_clears_waiting_and_touches():
    clock = _Clock()
    tracker = StallTracker(StallConfig(), now_fn=clock)
    sink, _ = _make_sink(tracker, consume_approval=lambda _rid: False)
    await sink(
        AgentEvent(
            state=AgentState.PERMISSION_REQUEST,
            iteration=1,
            agent_id="researcher",
            permission_request={
                "request_id": "r1",
                "tool_name": "bash",
                "risk": "high",
                "message": "m",
            },
        )
    )
    assert tracker.waiting is True
    clock.advance(10.0)
    sink.note_approval_resolved("r1")
    assert tracker.waiting is False
    assert tracker.last_progress_at == clock.t


@pytest.mark.asyncio()
async def test_dispatcher_resolve_approval_notifies_live_sink(monkeypatch):
    tracker = StallTracker(StallConfig())
    sink, _ = _make_sink(tracker, consume_approval=lambda _rid: False)
    sink._pending_approval_ids.append("req-live")
    tracker.set_state(in_tool=False, waiting=True)

    queue = _make_queue()
    dispatcher = ChatDispatcher(
        stream_id="s1",
        entry_queue=queue,
        run_id="orch-stall-approve",
        settings=OrchSettings(max_retries=0),
    )
    dispatcher._pending_approvals["req-live"] = "t1"
    dispatcher._live_sinks["t1"] = sink

    resolved = await dispatcher.resolve_approval("req-live", True)
    assert resolved is True
    assert tracker.waiting is False
    assert "req-live" not in sink._pending_approval_ids


class _QuietThenDoneAgent:
    """THINKING 后长时间静默（无进度事件）→ 触发停滞提醒；随后正常完成。"""

    def __init__(self, quiet_s: float = 0.12) -> None:
        self.quiet_s = quiet_s

    async def run_loop(self, messages, max_iterations=None, llm_config=None):
        yield AgentEvent(state=AgentState.THINKING, iteration=0)
        await asyncio.sleep(self.quiet_s)
        yield AgentEvent(state=AgentState.DONE, content="最终完成")


def _enable_stall_env(monkeypatch, **overrides):
    values = {
        ENV_GUARD: "1",
        ENV_IDLE_S: "0.03",
        ENV_IN_TOOL_S: "0.05",
        ENV_POLL_S: "0.01",
        ENV_MAX_REMINDERS: "2",
        ENV_BACKOFF: "2.0",
    }
    values.update(overrides)
    for key, value in values.items():
        monkeypatch.setenv(key, value)


@pytest.mark.asyncio()
async def test_dispatcher_stall_watchdog_emits_backoff_reminders(monkeypatch):
    _enable_stall_env(monkeypatch)
    calls: List[Dict[str, Any]] = []
    original = SubagentEventSink.emit_task_stalled

    async def _spy(self, payload):
        calls.append(dict(payload))
        await original(self, payload)

    monkeypatch.setattr(SubagentEventSink, "emit_task_stalled", _spy)

    queue = _make_queue()
    dispatcher = ChatDispatcher(
        stream_id="s1",
        entry_queue=queue,
        run_id="orch-stall-1",
        settings=OrchSettings(max_retries=0),
    )
    with _patch_subagents(_QuietThenDoneAgent(quiet_s=0.16)):
        aggregated = await dispatcher.dispatch(
            [{"agent_id": "researcher", "goal": "静默任务"}]
        )

    # 后台退避提醒不杀任务 —— 最终仍正常完成
    assert "最终完成" in aggregated
    statuses = _collect_task_status_events(queue)
    assert statuses[-1]["status"] == "done"

    assert len(calls) >= 2
    assert calls[0]["tier"] == "idle"
    assert calls[0]["ordinal"] == 1
    assert calls[1]["ordinal"] == 2

    notifications = _drain_notifications()
    stalled = [n for n in notifications if n["kind"] == "orch_run_stalled"]
    assert stalled


@pytest.mark.asyncio()
async def test_dispatcher_stall_guard_disabled_via_env(monkeypatch):
    _enable_stall_env(monkeypatch, **{ENV_GUARD: "0"})
    calls: List[Dict[str, Any]] = []

    async def _spy(self, payload):
        calls.append(dict(payload))

    monkeypatch.setattr(SubagentEventSink, "emit_task_stalled", _spy)
    queue = _make_queue()
    dispatcher = ChatDispatcher(
        stream_id="s1",
        entry_queue=queue,
        run_id="orch-stall-2",
        settings=OrchSettings(max_retries=0),
    )
    with _patch_subagents(_QuietThenDoneAgent(quiet_s=0.08)):
        aggregated = await dispatcher.dispatch(
            [{"agent_id": "researcher", "goal": "静默任务"}]
        )
    assert "最终完成" in aggregated
    assert calls == []
