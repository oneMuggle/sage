"""LaneHeartbeatPinger — 心跳生产端接线单元测试（2026-12-06）。

覆盖：
- start() 立即 ping，随后按 interval 周期 ping；
- update_heartbeat 抛错被吞掉（观测不杀执行）；
- stop() 幂等，未启动/重复停止安全；
- run_lane_with_retry 执行期间确实驱动 pinger（含 retry 循环）。
"""

from __future__ import annotations

import asyncio

import pytest

from backend.orchestration.heartbeat import LaneHeartbeatPinger
from backend.orchestration.models import Lane
from backend.orchestration.subagent_runner import run_lane_with_retry

pytestmark = pytest.mark.unit


class _CountingRegistry:
    def __init__(self) -> None:
        self.pings = []

    def update_heartbeat(self, lane_id):
        self.pings.append(lane_id)
        return True


class _RaisingRegistry:
    def update_heartbeat(self, lane_id):
        raise RuntimeError("db gone")


def _make_lane(lane_id="lane-hb"):
    return Lane(lane_id=lane_id, task_id="task-hb")


async def _wait_for_pings(registry, count, timeout=1.0):
    """轮询到指定 ping 次数（避免固定 sleep 在 CI 负载下偶发不足）。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while len(registry.pings) < count and loop.time() < deadline:
        await asyncio.sleep(0.005)
    return len(registry.pings)


@pytest.mark.asyncio()
async def test_pinger_pings_immediately_and_periodically():
    registry = _CountingRegistry()
    pinger = LaneHeartbeatPinger(registry, "lane-hb", interval_s=0.01)
    pinger.start()
    try:
        pings = await _wait_for_pings(registry, 3)
    finally:
        await pinger.stop()
    # 立即 1 次 + 至少 2 次周期 ping
    assert pings >= 3
    assert set(registry.pings) == {"lane-hb"}


@pytest.mark.asyncio()
async def test_pinger_swallows_registry_errors():
    pinger = LaneHeartbeatPinger(_RaisingRegistry(), "lane-hb", interval_s=0.01)
    pinger.start()
    await asyncio.sleep(0.03)
    await pinger.stop()  # 未抛错即通过
    assert pinger._task is None


@pytest.mark.asyncio()
async def test_stop_is_idempotent_and_safe_before_start():
    pinger = LaneHeartbeatPinger(_CountingRegistry(), "lane-hb")
    await pinger.stop()  # 未启动安全
    pinger.start()
    await pinger.stop()
    await pinger.stop()  # 重复停止安全
    assert pinger._task is None


class _FakeExecutor:
    def __init__(self, results, registry=None):
        self._results = list(results)
        self.calls = 0
        self.lane_registry = registry

    async def execute_lane(self, lane, agent_id):
        self.calls += 1
        await asyncio.sleep(0)
        return self._results.pop(0)


@pytest.mark.asyncio()
async def test_run_lane_with_retry_drives_heartbeat_pings():
    registry = _CountingRegistry()
    executor = _FakeExecutor([{"status": "succeeded"}], registry=registry)
    result = await run_lane_with_retry(executor, _make_lane(), None)
    assert result == {"status": "succeeded"}
    assert registry.pings, "执行期间应至少 ping 一次"
    assert registry.pings[0] == "lane-hb"


@pytest.mark.asyncio()
async def test_run_lane_with_retry_retry_loop_also_pings():
    registry = _CountingRegistry()
    executor = _FakeExecutor(
        [{"status": "retrying"}, {"status": "succeeded"}], registry=registry
    )
    result = await run_lane_with_retry(executor, _make_lane(), None)
    assert result == {"status": "succeeded"}
    assert executor.calls == 2
    assert registry.pings


@pytest.mark.asyncio()
async def test_run_lane_with_retry_without_registry_is_safe():
    executor = _FakeExecutor([{"status": "succeeded"}], registry=None)
    result = await run_lane_with_retry(executor, _make_lane(), None)
    assert result == {"status": "succeeded"}


class _BoomExecutor(_FakeExecutor):
    async def execute_lane(self, lane, agent_id):
        self.calls += 1
        # 让出一次事件循环，确保 pinger 的立即 ping 先被调度。
        await asyncio.sleep(0)
        raise RuntimeError("boom")


@pytest.mark.asyncio()
async def test_run_lane_with_retry_stops_pinger_on_exception():
    """异常路径：finally 必须取消 pinger —— 事后不再有周期 ping。"""
    registry = _CountingRegistry()
    executor = _BoomExecutor([], registry=registry)

    with pytest.raises(RuntimeError):
        await run_lane_with_retry(
            executor, _make_lane(), None, heartbeat_interval_s=0.01
        )

    pings_at_stop = len(registry.pings)
    assert pings_at_stop >= 1  # start() 的立即 ping 已发生
    await asyncio.sleep(0.05)
    assert len(registry.pings) == pings_at_stop  # pinger 已停止，不再累加
