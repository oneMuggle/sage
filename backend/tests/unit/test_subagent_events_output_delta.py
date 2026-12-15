"""P2-Q: SubagentEventSink 输出流式化（task.step.output_delta）单元测试。

覆盖：content/reasoning 增量节流合并（300ms/2KB）与边界 flush、预算（字符 +
事件数）封顶、按流记录 iteration、无 publisher noop 且不占 mirror 预算、
提问恢复顺序。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from backend.core.legacy.agent_state import AgentEvent, AgentState, ToolCallRequest
from backend.orchestration import subagent_events as se_mod
from backend.orchestration.subagent_events import (
    MAX_EVENTS_PER_SUBTASK,
    PHASE_TOOL_CALL,
    SubagentEventSink,
)

pytestmark = pytest.mark.unit


class _RecordingPublisher:
    """记录 canonical RunEvent 的假 EventHub（接口: ``await hub.publish(e)``）。"""

    def __init__(self) -> None:
        self.events: List[Any] = []

    async def publish(self, event: Any) -> None:
        self.events.append(event)

    __call__ = publish

    @property
    def types(self) -> List[str]:
        return [getattr(e, "event_type", None) for e in self.events]


def _make_sink(publisher: Optional[_RecordingPublisher] = None,
               budget: int = MAX_EVENTS_PER_SUBTASK) -> tuple:
    """构造 sink + 聊天镜像收集列表（与 test_subagent_events 同形）。"""
    mirror: List[Dict[str, Any]] = []
    approvals: List[str] = []
    sink = SubagentEventSink(
        run_id="orch-test",
        task_id="t1",
        entity_task_id="t1",
        agent_id="researcher",
        goal="调研 X",
        parent_tool_call_id="call-1",
        emit_chat=mirror.append,
        publish_event=publisher,
        note_approval=approvals.append,
        max_events=budget,
    )
    return sink, mirror, approvals


def _acting(tool_id: str = "tc-1", name: str = "read_file",
            arguments: Optional[Dict[str, Any]] = None) -> AgentEvent:
    return AgentEvent(
        state=AgentState.ACTING,
        iteration=1,
        agent_id="researcher",
        tool_call=ToolCallRequest(id=tool_id, name=name, arguments=arguments or {}),
    )


def _question(question: str = "需要选择哪个数据库？") -> AgentEvent:
    return AgentEvent(
        state=AgentState.ASK_USER_QUESTION,
        iteration=2,
        agent_id="researcher",
        user_question={"question": question},
    )


# ---------------------------------------------------------------------------
# P2-Q: output_delta 输出流式化
# ---------------------------------------------------------------------------


def _content_delta(text: str, iteration: int = 0) -> AgentEvent:
    return AgentEvent(
        state=AgentState.CONTENT_DELTA,
        iteration=iteration,
        agent_id="researcher",
        content=text,
    )


def _reasoning_delta(text: str, iteration: int = 0) -> AgentEvent:
    return AgentEvent(
        state=AgentState.REASONING_DELTA,
        iteration=iteration,
        agent_id="researcher",
        reasoning=text,
    )


class _Clock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


@pytest.mark.asyncio()
async def test_sink_output_delta_coalesces_and_flushes_on_boundary(monkeypatch):
    """content/reasoning 增量节流合并；ACTING 边界前 flush；无 step_id/无镜像。"""
    clock = _Clock()
    monkeypatch.setattr(se_mod, "_mono", clock)
    publisher = _RecordingPublisher()
    sink, mirror, _ = _make_sink(publisher)

    await sink(_reasoning_delta("想", iteration=0))  # 首次（距 0 已超间隔）立即 flush
    clock.now = 100.1
    await sink(_content_delta("你", iteration=0))  # 300ms 内 → 缓冲
    clock.now = 100.2
    await sink(_content_delta("好", iteration=0))
    assert publisher.types == ["task.step.output_delta"]

    await sink(_acting())  # 边界 → flush content 尾块后再发 step.started

    assert publisher.types == [
        "task.step.output_delta",
        "task.step.output_delta",
        "task.step.started",
    ]
    first, second = publisher.events[0], publisher.events[1]
    assert first.entity == {"task_id": "t1", "agent_id": "researcher"}
    assert first.payload == {"stream": "reasoning", "delta": "想", "iteration": 0}
    assert second.payload == {"stream": "content", "delta": "你好", "iteration": 0}
    # 输出增量不进聊天镜像（避免刷屏；镜像保持 acting 一条）
    assert [m["phase"] for m in mirror if m.get("state") == "subagent_event"] == [
        PHASE_TOOL_CALL
    ]


@pytest.mark.asyncio()
async def test_sink_output_delta_threshold_flushes_without_waiting(monkeypatch):
    """单流缓冲达 2KB 立即 flush（无需等间隔/边界）。"""
    clock = _Clock()
    monkeypatch.setattr(se_mod, "_mono", clock)
    publisher = _RecordingPublisher()
    sink, _, _ = _make_sink(publisher)

    await sink(_content_delta("a", iteration=0))  # 首次 flush（last=0）
    clock.now = 101.0
    await sink(_content_delta("x" * (se_mod.OUTPUT_FLUSH_CHARS + 10), iteration=1))
    assert publisher.types == ["task.step.output_delta", "task.step.output_delta"]
    assert publisher.events[1].payload["stream"] == "content"
    assert publisher.events[1].payload["iteration"] == 1
    assert len(publisher.events[1].payload["delta"]) == se_mod.OUTPUT_FLUSH_CHARS + 10


@pytest.mark.asyncio()
async def test_sink_output_delta_budget_caps_total(monkeypatch):
    """累计字符预算封顶后静默停发（尾块被截断到剩余额度）。"""
    clock = _Clock()
    monkeypatch.setattr(se_mod, "_mono", clock)
    monkeypatch.setattr(se_mod, "MAX_OUTPUT_DELTA_CHARS", 10)
    publisher = _RecordingPublisher()
    sink, _, _ = _make_sink(publisher)

    await sink(_content_delta("12345678", iteration=0))  # flush 8/10
    clock.now += 1.0
    await sink(_content_delta("abcdefgh", iteration=0))  # 剩余 2 → 截断 "ab"
    clock.now += 1.0
    await sink(_content_delta("zzz", iteration=0))  # 预算耗尽 → 不再缓冲/发射
    await sink(_acting())

    deltas = [
        e.payload["delta"]
        for e in publisher.events
        if e.event_type == "task.step.output_delta"
    ]
    assert deltas == ["12345678", "ab"]
    assert publisher.types[-1] == "task.step.started"


@pytest.mark.asyncio()
async def test_sink_output_delta_noop_without_publisher_and_keeps_mirror_budget():
    """publish_event=None（合成 run）→ noop；输出增量不消耗 mirror 事件预算。"""
    sink, mirror, _ = _make_sink(None, budget=1)

    await sink(_content_delta("hi"))
    await sink(_reasoning_delta("想"))
    await sink(_acting())  # 仍应拿到唯一镜像预算

    assert [m["phase"] for m in mirror if m.get("state") == "subagent_event"] == [
        PHASE_TOOL_CALL
    ]


@pytest.mark.asyncio()
async def test_sink_output_delta_flushes_before_each_boundary_state(monkeypatch):
    """各类非增量边界（THINKING/STEP_DONE/DONE/FAILED/checkpoint/提问）前都 flush 尾块。"""
    clock = _Clock()
    monkeypatch.setattr(se_mod, "_mono", clock)
    publisher = _RecordingPublisher()
    sink, _, _ = _make_sink(publisher)

    await sink(_content_delta("warm"))  # 首次 flush（last=0）
    boundaries = [
        AgentEvent(state=AgentState.THINKING, iteration=1, agent_id="researcher"),
        AgentEvent(state=AgentState.STEP_DONE, iteration=1, agent_id="researcher"),
        AgentEvent(state=AgentState.DONE, iteration=1, content="终稿"),
        AgentEvent(state=AgentState.FAILED, iteration=1, error="boom"),
        AgentEvent(
            state=AgentState.ITERATION_CHECKPOINT,
            iteration=1,
            budget_info={"previous_budget": 5, "next_budget": 8, "extensions": 1},
        ),
        AgentEvent(
            state=AgentState.ASK_USER_QUESTION,
            iteration=1,
            user_question={"request_id": "q1", "question": "确认？"},
        ),
    ]
    expected = 1
    for idx, boundary in enumerate(boundaries):
        clock.now += 0.05  # 同间隔内 → 仅缓冲不 flush
        await sink(_content_delta(f"tail{idx}", iteration=1))
        assert len([e for e in publisher.events if e.event_type == "task.step.output_delta"]) == expected
        await sink(boundary)  # 边界 → flush
        expected += 1
        assert len([e for e in publisher.events if e.event_type == "task.step.output_delta"]) == expected


@pytest.mark.asyncio()
async def test_sink_output_delta_tracks_iteration_per_stream(monkeypatch):
    """reasoning/content 两路流各自记录 iteration（不互相覆盖）。"""
    clock = _Clock()
    monkeypatch.setattr(se_mod, "_mono", clock)
    publisher = _RecordingPublisher()
    sink, _, _ = _make_sink(publisher)

    await sink(_content_delta("warm", iteration=0))  # 首次 flush
    clock.now = 100.1
    await sink(_reasoning_delta("想", iteration=0))
    await sink(_content_delta("答", iteration=1))
    await sink(_acting())  # 边界 flush

    deltas = [e for e in publisher.events if e.event_type == "task.step.output_delta"]
    assert [(d.payload["stream"], d.payload["iteration"]) for d in deltas[-2:]] == [
        ("reasoning", 0),
        ("content", 1),
    ]


@pytest.mark.asyncio()
async def test_sink_output_delta_event_count_budget(monkeypatch):
    """慢速小增量流也受事件数硬上限保护（超限后静默停发）。"""
    clock = _Clock()
    monkeypatch.setattr(se_mod, "_mono", clock)
    monkeypatch.setattr(se_mod, "MAX_OUTPUT_DELTA_EVENTS", 2)
    publisher = _RecordingPublisher()
    sink, _, _ = _make_sink(publisher)

    for i in range(4):
        clock.now += 1.0  # 每次间隔超阈值 → 每块都 flush
        await sink(_content_delta(f"chunk{i}", iteration=i))

    deltas = [e for e in publisher.events if e.event_type == "task.step.output_delta"]
    assert [d.payload["delta"] for d in deltas] == ["chunk0", "chunk1"]


@pytest.mark.asyncio()
async def test_sink_output_delta_after_question_resumes_first(monkeypatch):
    """提问等待后首个 delta：先补发 task.started(resumed_from) 再产 output_delta。"""
    clock = _Clock()
    monkeypatch.setattr(se_mod, "_mono", clock)
    publisher = _RecordingPublisher()
    sink, _, _ = _make_sink(publisher)

    await sink(_question("确认？"))
    clock.now = 100.0
    await sink(_content_delta("恢复输出", iteration=1))

    types = publisher.types
    assert types.index("task.started") < types.index("task.step.output_delta")
    resumed = next(e for e in publisher.events if e.event_type == "task.started")
    assert resumed.payload.get("resumed_from") == "waiting_input"
