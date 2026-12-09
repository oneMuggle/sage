"""lane.stalled 心跳外显事件测试（2026-12-08）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.orchestration import lane_health


class _FakeHub:
    def __init__(self) -> None:
        self.events = []

    async def publish(self, event):
        self.events.append(event)
        return event


def _lane() -> SimpleNamespace:
    return SimpleNamespace(
        lane_id="lane-1",
        task_id="task-t1",
        agent_id="coder",
        run_id="orch-run-1",
        metadata={"task_id": "t1"},
        heartbeat=SimpleNamespace(
            last_ping_at=1_000,
            status=SimpleNamespace(value="stalled"),
        ),
    )


@pytest.mark.asyncio()
async def test_stalled_callback_publishes_lane_stalled(monkeypatch):
    hub = _FakeHub()
    monkeypatch.setattr(
        "backend.api.orch_run_control.get_event_hub", lambda: hub
    )

    callback = lane_health.make_lane_health_callback("stalled")
    await callback(_lane())

    assert len(hub.events) == 1
    event = hub.events[0]
    assert event.event_type == "lane.stalled"
    assert event.run_id == "orch-run-1"
    assert event.producer == "heartbeat-monitor"
    assert event.entity["lane_id"] == "lane-1"
    assert event.entity["task_id"] == "t1"
    assert event.payload["status"] == "stalled"
    assert event.payload["interrupt_grace"] is False
    assert isinstance(event.payload["age_ms"], int)


@pytest.mark.asyncio()
async def test_dead_callback_marks_interrupt_grace(monkeypatch):
    hub = _FakeHub()
    monkeypatch.setattr(
        "backend.api.orch_run_control.get_event_hub", lambda: hub
    )

    await lane_health.make_lane_health_callback("dead")(_lane())

    assert hub.events[0].payload["status"] == "dead"
    assert hub.events[0].payload["interrupt_grace"] is True


@pytest.mark.asyncio()
async def test_callback_skips_lane_without_run(monkeypatch):
    hub = _FakeHub()
    monkeypatch.setattr(
        "backend.api.orch_run_control.get_event_hub", lambda: hub
    )
    lane = _lane()
    lane.run_id = None

    await lane_health.make_lane_health_callback("stalled")(lane)

    assert hub.events == []


@pytest.mark.asyncio()
async def test_callback_swallows_hub_errors(monkeypatch):
    class _BoomHub:
        async def publish(self, event):
            raise RuntimeError("hub down")

    monkeypatch.setattr(
        "backend.api.orch_run_control.get_event_hub", lambda: _BoomHub()
    )

    # 观测绝不杀执行：异常被吞掉，调用不抛出。
    await lane_health.make_lane_health_callback("stalled")(_lane())


def test_callback_rejects_unknown_kind():
    with pytest.raises(ValueError, match="未知心跳健康类型"):
        lane_health.make_lane_health_callback("melting")
