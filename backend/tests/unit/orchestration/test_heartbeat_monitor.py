"""R116 — HeartbeatMonitor 车道心跳监控单元测试。

覆盖 HEALTHY/STALLED/TRANSPORT_DEAD 状态转换、回调触发、
transport_alive 检查、heartbeat=None 安全跳过、生命周期管理。
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from backend.orchestration.heartbeat import HeartbeatMonitor
from backend.orchestration.models import (
    HeartbeatStatus,
    Lane,
    LaneHeartbeat,
    LaneStatus,
)

pytestmark = pytest.mark.unit


def _make_lane(lane_id="lane-1", ping_ago_s=0.0, transport_alive=True,
               status=LaneStatus.RUNNING):
    # 生产模型 LaneHeartbeat.last_ping_at 是毫秒（models.py），假时间戳必须同单位，
    # 否则测试会掩盖 check_heartbeats 的秒/毫秒混用缺陷（2026-12-05 修复）。
    return SimpleNamespace(
        id=lane_id,
        status=status,
        heartbeat=SimpleNamespace(
            last_ping_at=int(time.time() * 1000) - int(ping_ago_s * 1000),
            transport_alive=transport_alive,
            status=HeartbeatStatus.HEALTHY,
        ),
    )


def _make_real_lane(lane_id="lane-real", ping_ago_s=0.0):
    """真实 Lane/LaneHeartbeat 模型（毫秒语义），防假时间戳再次掩盖单位缺陷。"""
    lane = Lane(lane_id=lane_id, task_id="task-x", status=LaneStatus.RUNNING)
    lane.heartbeat = LaneHeartbeat(
        last_ping_at=int(time.time() * 1000) - int(ping_ago_s * 1000)
    )
    return lane


class _FakeRegistry:
    def __init__(self, lanes=None):
        self._lanes = lanes or []
        self.updated = []

    def list_lanes_by_status(self, status):
        return [ln for ln in self._lanes if ln.status == status]

    def update_lane(self, lane):
        self.updated.append(lane)
        return True


class _Callbacks:
    def __init__(self):
        self.stalled = []
        self.dead = []

    async def on_stalled(self, lane):
        self.stalled.append(lane)

    async def on_dead(self, lane):
        self.dead.append(lane)


@pytest.mark.asyncio()
async def test_healthy_lane_stays_healthy():
    fresh = _make_lane(ping_ago_s=0)
    registry = _FakeRegistry([fresh])
    dead_calls = []
    async def on_dead(ln):
        dead_calls.append(ln)
    monitor = HeartbeatMonitor(registry, stalled_after=300.0, dead_after=600.0, on_dead=on_dead)
    await monitor.check_heartbeats()
    assert fresh.heartbeat.status == HeartbeatStatus.HEALTHY
    assert not dead_calls


@pytest.mark.asyncio()
async def test_stalled_lane_triggers_on_stalled():
    stalled_calls = []
    stale = _make_lane(ping_ago_s=400)

    async def on_stalled(ln):
        stalled_calls.append(ln)

    async def on_dead(ln):
        dead_calls.append(ln)

    dead_calls = []
    registry = _FakeRegistry([stale])
    monitor = HeartbeatMonitor(
        registry, stalled_after=300.0, dead_after=600.0,
        on_stalled=on_stalled, on_dead=on_dead,
    )
    await monitor.check_heartbeats()
    assert stale.heartbeat.status == HeartbeatStatus.STALLED
    assert len(stalled_calls) == 1
    assert not dead_calls


@pytest.mark.asyncio()
async def test_dead_lane_triggers_on_dead():
    dead_lane = _make_lane(ping_ago_s=700)
    dead_calls = []

    async def on_dead(ln):
        dead_calls.append(ln)

    registry = _FakeRegistry([dead_lane])
    monitor = HeartbeatMonitor(
        registry, stalled_after=300.0, dead_after=600.0,
        on_stalled=None, on_dead=on_dead,
    )
    await monitor.check_heartbeats()
    assert dead_lane.heartbeat.status == HeartbeatStatus.TRANSPORT_DEAD
    assert len(dead_calls) == 1


@pytest.mark.asyncio()
async def test_transport_dead_immediately_triggers_on_dead():
    lane = _make_lane(transport_alive=False)
    dead_calls = []

    async def on_dead(ln):
        dead_calls.append(ln)

    registry = _FakeRegistry([lane])
    monitor = HeartbeatMonitor(
        registry, stalled_after=300.0, dead_after=600.0,
        on_stalled=None, on_dead=on_dead,
    )
    await monitor.check_heartbeats()
    assert lane.heartbeat.status == HeartbeatStatus.TRANSPORT_DEAD
    assert len(dead_calls) == 1


@pytest.mark.asyncio()
async def test_no_heartbeat_skipped():
    lane = _make_lane()
    lane.heartbeat = None
    registry = _FakeRegistry([lane])
    monitor = HeartbeatMonitor(registry, stalled_after=300.0, dead_after=600.0)
    await monitor.check_heartbeats()


@pytest.mark.asyncio()
async def test_mixed_lanes_each_get_correct_status():
    healthy = _make_lane("h", ping_ago_s=0)
    stale = _make_lane("s", ping_ago_s=400)
    dead = _make_lane("d", ping_ago_s=700)
    stalled_calls = []
    dead_calls = []

    async def on_stalled(ln):
        stalled_calls.append(ln)

    async def on_dead(ln):
        dead_calls.append(ln)

    registry = _FakeRegistry([healthy, stale, dead])
    monitor = HeartbeatMonitor(
        registry, stalled_after=300.0, dead_after=600.0,
        on_stalled=on_stalled, on_dead=on_dead,
    )
    await monitor.check_heartbeats()
    assert healthy.heartbeat.status == HeartbeatStatus.HEALTHY
    assert stale.heartbeat.status == HeartbeatStatus.STALLED
    assert dead.heartbeat.status == HeartbeatStatus.TRANSPORT_DEAD


@pytest.mark.asyncio()
async def test_non_running_lanes_not_checked():
    done = _make_lane(status=LaneStatus.SUCCEEDED)
    registry = _FakeRegistry([done])
    monitor = HeartbeatMonitor(registry, stalled_after=300.0, dead_after=600.0)
    await monitor.check_heartbeats()
    assert done.heartbeat.status == HeartbeatStatus.HEALTHY


@pytest.mark.asyncio()
async def test_real_lane_model_millisecond_timestamps_stall_correctly():
    """回归（2026-12-05）：真实模型 last_ping_at 为毫秒，检查必须按毫秒比较。"""
    stale = _make_real_lane("lane-stale", ping_ago_s=400)
    dead = _make_real_lane("lane-dead", ping_ago_s=700)
    stalled_calls = []
    dead_calls = []

    async def on_stalled(ln):
        stalled_calls.append(ln)

    async def on_dead(ln):
        dead_calls.append(ln)

    registry = _FakeRegistry([stale, dead])
    monitor = HeartbeatMonitor(
        registry, stalled_after=300.0, dead_after=600.0,
        on_stalled=on_stalled, on_dead=on_dead,
    )
    await monitor.check_heartbeats()
    assert stale.heartbeat.status == HeartbeatStatus.STALLED
    assert dead.heartbeat.status == HeartbeatStatus.TRANSPORT_DEAD
    assert stalled_calls == [stale]
    assert dead_calls == [dead]


def test_monitor_start_stop_lifecycle():
    monitor = HeartbeatMonitor(_FakeRegistry([]), check_interval=0.05)
    assert monitor._monitor_task is None
    asyncio.run(monitor.start())
    assert monitor._monitor_task is not None
    task = monitor._monitor_task
    asyncio.run(monitor.start())
    assert monitor._monitor_task is task
    asyncio.run(monitor.stop())
    assert monitor._monitor_task is None


def test_stop_on_never_started_is_safe():
    HeartbeatMonitor(_FakeRegistry([])).stop()
