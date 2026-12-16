"""全局子代理容量治理（P2-R，第五轮对标批次 C）。

把"同时能跑多少个子代理 / 一个 run 最多派生多少个子代理"从各调用点散落
的私有信号量收敛到进程级单一闸门（对标 deepseek-harness ``ActivationPool``
进程级容量池 / ZCode seat gate / openclaw per-parent lane）：

- **全局并发席位**：``seat(run_key)`` / ``acquire(run_key)`` 申请一个席位，
  跨 ``ChatDispatcher``、``orchestration_router._execute_plan_lanes``、
  ``agent`` 工具（含后台通路）共享；超出全局上限（默认 12，env
  ``SAGE_GLOBAL_MAX_CONCURRENT_SUBAGENTS``）时 FIFO 排队等待，不拒绝不丢。
  席位用自建 waiter 队列移交（不依赖 ``asyncio.Semaphore`` 的 loop 绑定，
  py3.8 多事件循环测试安全）。
- **单 run 子代理总数**：``try_reserve_total(run_key, limit)`` 对每个 run
  （或非编排会话的 stream_id）计数，超过 ``OrchSettings.max_total_subagents_per_run``
  （默认 24，0 = 不限）时返回 ``(False, used)`` 由调用方显式拒绝。
- **可观测**：``snapshot()`` 暴露 in_use / waiting / peak / run_totals /
  ``denied_run_total``；测试经 ``reset_subagent_governor()`` 复位。

单例见 ``get_subagent_governor()``。
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections import deque
from contextlib import asynccontextmanager, suppress
from typing import Any, AsyncIterator, Deque, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

#: 进程级全局并发子代理上限默认值（3× 默认单 run 并发 4，防 N 会话 ×4 失控）。
DEFAULT_GLOBAL_MAX_CONCURRENT = 12

#: 单 run 子代理总数上限默认值（0 = 不限）。
DEFAULT_MAX_TOTAL_PER_RUN = 24

ENV_GLOBAL_MAX_CONCURRENT = "SAGE_GLOBAL_MAX_CONCURRENT_SUBAGENTS"
ENV_MAX_TOTAL_PER_RUN = "SAGE_MAX_TOTAL_SUBAGENTS_PER_RUN"

#: run 总数计数表容量上限（FIFO 淘汰最旧键，防长进程无限增长）。
_MAX_TRACKED_RUNS = 512


def _env_int(name: str, default: int) -> int:
    """读取非负整数环境变量；缺失/非法/负数回落默认。"""
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        logger.warning("忽略非法环境变量 %s=%r（回落默认 %d）", name, raw, default)
        return default
    if value < 0:
        logger.warning("忽略负数环境变量 %s=%r（回落默认 %d）", name, raw, default)
        return default
    return value


class _Waiter:
    """排队等待全局席位的协程句柄。"""

    __slots__ = ("loop", "future", "granted")

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.future: Any = self.loop.create_future()
        self.granted = False


class SubagentSeat:
    """一次已获授予的全局席位；``release()`` 幂等。"""

    __slots__ = ("_governor", "run_key", "_released", "_lock")

    def __init__(self, governor: SubagentCapacityGovernor, run_key: str) -> None:
        self._governor = governor
        self.run_key = run_key
        self._released = False
        self._lock = threading.Lock()

    def release(self) -> None:
        """释放席位（幂等；重复调用不重复回收）。"""
        with self._lock:
            if self._released:
                return
            self._released = True
        self._governor._release_seat()


class SubagentCapacityGovernor:
    """进程级子代理容量协调器（并发席位池 + per-run 总数计数）。"""

    def __init__(
        self,
        max_concurrent: Optional[int] = None,
        max_total_per_run: Optional[int] = None,
    ) -> None:
        if max_concurrent is None:
            max_concurrent = _env_int(
                ENV_GLOBAL_MAX_CONCURRENT, DEFAULT_GLOBAL_MAX_CONCURRENT
            )
        self.max_concurrent = max(1, int(max_concurrent))
        if max_total_per_run is None:
            max_total_per_run = _env_int(
                ENV_MAX_TOTAL_PER_RUN, DEFAULT_MAX_TOTAL_PER_RUN
            )
        self.max_total_per_run = max(0, int(max_total_per_run))
        self._lock = threading.RLock()
        self._in_use = 0
        self._peak_in_use = 0
        self._waiters: Deque[_Waiter] = deque()
        self._totals: Dict[str, int] = {}
        self._denied_run_total = 0

    # ─── 全局并发席位 ────────────────────────────────────────────────

    async def acquire(self, run_key: str = "") -> SubagentSeat:
        """申请一个全局席位（无空位时 FIFO 排队，不拒绝）。"""
        with self._lock:
            if self._in_use < self.max_concurrent:
                self._in_use += 1
                self._peak_in_use = max(self._peak_in_use, self._in_use)
                return SubagentSeat(self, run_key)
            waiter = _Waiter()
            self._waiters.append(waiter)
        try:
            await waiter.future
        except asyncio.CancelledError:
            # 等待中取消：未获授予 → 移出队列；已获授予（席位已移交给我们，
            # 但任务在恢复前被取消）→ 继续移交/回收，绝不泄漏席位。
            with self._lock:
                if waiter.granted:
                    self._handoff_or_release_locked()
                else:
                    with suppress(ValueError):
                        self._waiters.remove(waiter)
            raise
        return SubagentSeat(self, run_key)

    @asynccontextmanager
    async def seat(self, run_key: str = "") -> AsyncIterator[SubagentSeat]:
        """异步上下文管理器：进入时占席位，退出时必释放。"""
        seat = await self.acquire(run_key)
        try:
            yield seat
        finally:
            seat.release()

    def _release_seat(self) -> None:
        with self._lock:
            self._handoff_or_release_locked()

    def _handoff_or_release_locked(self) -> None:
        """锁内把释放的席位移交给下一个 waiter；无 waiter 才回减 in_use。"""
        while self._waiters:
            waiter = self._waiters.popleft()
            if waiter.future.done():
                continue
            waiter.granted = True
            future = waiter.future

            def _resolve(fut: Any = future) -> None:
                if fut.done():
                    return
                fut.set_result(True)

            try:
                waiter.loop.call_soon_threadsafe(_resolve)
            except RuntimeError:
                # waiter 的事件循环已关闭 —— 尝试下一个 waiter。
                waiter.granted = False
                continue
            return
        if self._in_use > 0:
            self._in_use -= 1

    # ─── per-run 子代理总数 ──────────────────────────────────────────

    def try_reserve_total(
        self, run_key: str, limit: Optional[int] = None
    ) -> Tuple[bool, int]:
        """为 run 预留一个子代理总数名额，返回 ``(是否放行, 已用计数)``。

        - ``run_key`` 为空 → 无 run 维度不计数，恒放行；
        - ``limit`` 缺省用 governor 默认上限；``limit <= 0`` → 不限（仍累计计数）；
        - 达到上限 → 返回 ``(False, used)`` 且 ``denied_run_total += 1``。
        """
        if not run_key:
            return True, 0
        effective = self.max_total_per_run if limit is None else int(limit)
        with self._lock:
            used = self._totals.get(run_key, 0)
            if effective > 0 and used >= effective:
                self._denied_run_total += 1
                return False, used
            if run_key not in self._totals and len(self._totals) >= _MAX_TRACKED_RUNS:
                self._totals.pop(next(iter(self._totals)))
            self._totals[run_key] = used + 1
            return True, used + 1

    def total_for(self, run_key: str) -> int:
        """查询某 run 已预留的子代理总数。"""
        with self._lock:
            return self._totals.get(run_key, 0)

    # ─── 诊断 / 测试 ─────────────────────────────────────────────────

    def snapshot(self) -> Dict[str, Any]:
        """返回当前容量状态快照（诊断 / 测试用）。"""
        with self._lock:
            return {
                "max_concurrent": self.max_concurrent,
                "max_total_per_run": self.max_total_per_run,
                "in_use": self._in_use,
                "waiting": len(self._waiters),
                "peak_in_use": self._peak_in_use,
                "run_totals": dict(self._totals),
                "denied_run_total": self._denied_run_total,
            }

    def reset(self) -> None:
        """清空全部运行态（测试用；不触碰已持有的 seat 对象引用）。"""
        with self._lock:
            self._in_use = 0
            self._peak_in_use = 0
            self._waiters.clear()
            self._totals.clear()
            self._denied_run_total = 0


_governor: Optional[SubagentCapacityGovernor] = None
_governor_lock = threading.Lock()


def get_subagent_governor() -> SubagentCapacityGovernor:
    """获取进程级全局子代理容量协调器单例。"""
    global _governor
    if _governor is None:
        with _governor_lock:
            if _governor is None:
                _governor = SubagentCapacityGovernor()
    return _governor


def reset_subagent_governor(
    governor: Optional[SubagentCapacityGovernor] = None,
) -> None:
    """重置单例（测试用；可注入自定义 governor）。"""
    global _governor
    with _governor_lock:
        _governor = governor


def resolve_max_total_per_run() -> int:
    """解析单 run 子代理总数上限（env 优先 → OrchSettings → 默认 24）。

    供无 OrchSettings 实例的调用方（``agent`` 工具）使用；读取失败 fail-open
    回落默认值，绝不因设置读取故障阻断子代理执行。
    """
    env_raw = os.environ.get(ENV_MAX_TOTAL_PER_RUN)
    if env_raw is not None and str(env_raw).strip() != "":
        return _env_int(ENV_MAX_TOTAL_PER_RUN, DEFAULT_MAX_TOTAL_PER_RUN)
    try:
        from backend.orchestration.orch_settings import load_orch_settings

        settings = load_orch_settings()
        return max(
            0,
            int(
                getattr(
                    settings,
                    "max_total_subagents_per_run",
                    DEFAULT_MAX_TOTAL_PER_RUN,
                )
            ),
        )
    except Exception:  # noqa: BLE001 — 设置读取故障不阻断执行
        logger.debug("读取 max_total_subagents_per_run 失败，回落默认", exc_info=True)
        return DEFAULT_MAX_TOTAL_PER_RUN


__all__ = [
    "DEFAULT_GLOBAL_MAX_CONCURRENT",
    "DEFAULT_MAX_TOTAL_PER_RUN",
    "ENV_GLOBAL_MAX_CONCURRENT",
    "ENV_MAX_TOTAL_PER_RUN",
    "SubagentCapacityGovernor",
    "SubagentSeat",
    "get_subagent_governor",
    "reset_subagent_governor",
    "resolve_max_total_per_run",
]
