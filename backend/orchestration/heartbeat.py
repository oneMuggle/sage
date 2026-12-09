"""
Heartbeat monitoring system for detecting stalled lanes.

Periodically scans running lanes and detects:
- Stalled lanes (no heartbeat for too long)
- Transport dead lanes (agent process died)

Triggers recovery policies when issues are detected.
"""
import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import Optional

from backend.orchestration.models import HeartbeatStatus, LaneStatus

logger = logging.getLogger(__name__)


class HeartbeatMonitor:
    """Monitors lane heartbeats and detects stalled executions."""

    def __init__(
        self,
        lane_registry,
        check_interval: float = 30.0,
        stalled_after: float = 300.0,
        dead_after: float = 600.0,
        on_stalled: Optional[Callable] = None,
        on_dead: Optional[Callable] = None,
    ):
        """
        Initialize heartbeat monitor.

        Args:
            lane_registry: LaneRegistry instance to monitor
            check_interval: Seconds between heartbeat checks (default 30s)
            stalled_after: Seconds without heartbeat before marking stalled (default 5min)
            dead_after: Seconds without heartbeat before marking dead (default 10min)
            on_stalled: Callback when lane becomes stalled
            on_dead: Callback when lane becomes dead
        """
        self.lane_registry = lane_registry
        self.check_interval = check_interval
        self.stalled_after = stalled_after
        self.dead_after = dead_after
        self.on_stalled = on_stalled
        self.on_dead = on_dead
        self._monitor_task: Optional[asyncio.Task] = None

    async def start(self):
        """Start the heartbeat monitor background task."""
        if self._monitor_task is None:
            self._monitor_task = asyncio.create_task(self._monitor_loop())

    async def stop(self):
        """Stop the heartbeat monitor background task."""
        if self._monitor_task is not None:
            self._monitor_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._monitor_task
            self._monitor_task = None

    async def _monitor_loop(self):
        """Main monitoring loop."""
        try:
            while True:
                await self.check_heartbeats()
                await asyncio.sleep(self.check_interval)
        except asyncio.CancelledError:
            raise

    async def check_heartbeats(self):
        """Check all running lanes for heartbeat health."""
        running_lanes = self.lane_registry.list_lanes_by_status(LaneStatus.RUNNING)

        # LaneHeartbeat.last_ping_at 是毫秒（见 models.py:199），阈值构造参数是
        # 秒 —— 统一换算到毫秒比较。2026-12-05 修复：此前用 time.time()（秒）
        # 直接相减，age 恒为负，monitor 永不触发。
        now_ms = int(time.time() * 1000)
        for lane in running_lanes:
            if lane.heartbeat is None:
                continue

            age_ms = now_ms - lane.heartbeat.last_ping_at
            # 2026-12-08（评审 M3）：只在状态**跃迁**时触发回调 —— 持续停滞的
            # lane 不得每 30s 重复外显 lane.stalled canonical 事件。
            previous_status = lane.heartbeat.status

            # Check if transport is dead
            if not lane.heartbeat.transport_alive:
                lane.heartbeat.status = HeartbeatStatus.TRANSPORT_DEAD
                self.lane_registry.update_lane(lane)
                if self.on_dead and previous_status != HeartbeatStatus.TRANSPORT_DEAD:
                    await self.on_dead(lane)
                continue

            # Check if dead (no heartbeat for too long)
            if age_ms > self.dead_after * 1000:
                lane.heartbeat.status = HeartbeatStatus.TRANSPORT_DEAD
                self.lane_registry.update_lane(lane)
                if self.on_dead and previous_status != HeartbeatStatus.TRANSPORT_DEAD:
                    await self.on_dead(lane)
                continue

            # Check if stalled (no heartbeat for a while)
            if age_ms > self.stalled_after * 1000:
                lane.heartbeat.status = HeartbeatStatus.STALLED
                self.lane_registry.update_lane(lane)
                if self.on_stalled and previous_status != HeartbeatStatus.STALLED:
                    await self.on_stalled(lane)
                continue

            # Healthy
            lane.heartbeat.status = HeartbeatStatus.HEALTHY
            self.lane_registry.update_lane(lane)


class LaneHeartbeatPinger:
    """为运行中的 lane 周期性刷新心跳的生产端（closes the 2026-12-06 gap）。

    ``LaneHeartbeat.last_ping_at`` 只在 ``Lane.mark_running`` 时初始化一次；
    此前没有任何生产调用方刷新它，``HeartbeatMonitor`` 会把所有运行超过
    ``stalled_after``（默认 300s）的 lane 误判为 STALLED。本类在
    ``run_lane_with_retry`` 的一次尝试外层启动，``finally`` 中停止 ——
    与 lane 生命周期严格对齐，不影响执行失败/取消路径。

    设计约束：
    - ``start()`` 立即 ping 一次，随后每 ``interval_s``（默认 60s）一次；
    - 任何异常（lane 已删除、测试桩无 registry）只记 debug —— 观测不杀执行；
    - ``stop()`` 幂等，重复调用与从未启动均安全。
    """

    def __init__(
        self,
        lane_registry,
        lane_id: str,
        interval_s: float = 60.0,
    ) -> None:
        self.lane_registry = lane_registry
        self.lane_id = lane_id
        self.interval_s = max(float(interval_s), 0.001)
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        """Start the background ping loop (no-op if already running)."""
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        """Cancel the ping loop; safe when never started or already stopped."""
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    def _ping(self) -> None:
        try:
            self.lane_registry.update_heartbeat(self.lane_id)
        except Exception as exc:  # noqa: BLE001 — 观测绝不杀死执行
            logger.debug("lane 心跳刷新失败 lane=%s: %s", self.lane_id, exc)

    async def _loop(self) -> None:
        self._ping()
        while True:
            await asyncio.sleep(self.interval_s)
            self._ping()
