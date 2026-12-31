# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""G25：事件条件即时触发 watcher。

条件触发目标（``trigger_mode=conditional``）此前只能等调度器每 5 分钟
的 tick 评估 ``execution_conditions``。本模块把文件事件与定时任务成功
事件变成「提前触发一次 tick」的信号源：

- **FILE 条件**：轮询 PENDING conditional 目标的 FILE 条件 path，对
  ``os.stat`` 做快照（存在性 + mtime），出现 / 消失 / mtime 变化即触发
  tick；首轮只建快照不触发（避免把启动前的旧状态误判为事件）。
- **TASK 条件**：``scheduler._record_run`` 成功写回后调
  ``notify_task_succeeded(task_id)``；若有 PENDING conditional 目标带该
  task_id 的 TASK 条件，立即触发 tick。

语义保证：watcher 只负责「事件发生 → 提前 tick」，权威判定仍由
``ConditionEvaluator`` 在 tick 中执行（AND 语义 / 异常视为未满足不变）；
5 分钟 cron tick 仍是兜底，事件触发把延迟从 ≤5 分钟降到 ≤poll_interval。
所有异常 fail-open——watcher 挂掉不得影响调度器或事件循环。

``SAGE_GOAL_CONDITION_WATCHER=0`` 可整体禁用（默认启）。
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.domain.autonomous_goals import GoalStatus
from backend.domain.execution_conditions import ConditionType, TriggerMode

logger = logging.getLogger(__name__)

#: 环境变量：设为 "0" 时禁用 watcher。
CONDITION_WATCHER_ENV = "SAGE_GOAL_CONDITION_WATCHER"
#: 默认轮询间隔（秒）。
DEFAULT_POLL_INTERVAL_SECONDS = 15.0

#: stat 快照值：(是否存在, mtime 秒；不存在时 None)。
_FileState = Tuple[bool, Optional[float]]


def _default_list_pending() -> List[Any]:
    """默认候选源：PENDING 目标（与调度器 tick 同源）。"""
    from backend.data.goal_repository import GoalRepository

    return GoalRepository().list_all(status=GoalStatus.PENDING, limit=100)


def _default_stat_probe(path: str) -> _FileState:
    """默认 stat 探针：(是否存在, mtime)；任何 OSError 视为不存在。"""
    try:
        info = Path(path).stat()
        return True, info.st_mtime
    except OSError:
        return False, None


class GoalConditionWatcher:
    """事件条件 watcher：FILE 轮询 diff + TASK 成功通知 → 提前触发 tick。"""

    def __init__(
        self,
        scheduler: Any,
        poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
        list_pending: Optional[Callable[[], List[Any]]] = None,
        stat_probe: Optional[Callable[[str], _FileState]] = None,
    ) -> None:
        self._scheduler = scheduler
        self.poll_interval = max(float(poll_interval), 0.1)
        self._list_pending = list_pending or _default_list_pending
        self._stat_probe = stat_probe or _default_stat_probe
        # 上一轮 FILE path 快照；None 表示尚未建立基线（首轮只建快照）。
        self._file_snapshot: Optional[Dict[str, _FileState]] = None
        self._stopped = False

    # ── 候选收集 ────────────────────────────────────────────────

    def _pending_conditional_goals(self) -> List[Any]:
        goals: List[Any] = []
        for goal in self._list_pending() or []:
            if getattr(goal, "status", None) != GoalStatus.PENDING:
                continue
            if getattr(goal, "trigger_mode", None) != TriggerMode.CONDITIONAL:
                continue
            goals.append(goal)
        return goals

    @staticmethod
    def _file_paths(goals: List[Any]) -> List[str]:
        paths: List[str] = []
        for goal in goals:
            for cond in getattr(goal, "execution_conditions", None) or []:
                if cond.type != ConditionType.FILE:
                    continue
                raw = str((cond.params or {}).get("path") or "").strip()
                if raw and raw not in paths:
                    paths.append(raw)
        return paths

    @staticmethod
    def _task_ids(goals: List[Any]) -> List[str]:
        task_ids: List[str] = []
        for goal in goals:
            for cond in getattr(goal, "execution_conditions", None) or []:
                if cond.type != ConditionType.TASK:
                    continue
                raw = str((cond.params or {}).get("task_id") or "").strip()
                if raw:
                    task_ids.append(raw)
        return task_ids

    # ── 触发 ────────────────────────────────────────────────────

    def _trigger(self, source: str, key: str) -> int:
        """提前触发一次调度 tick（tick 自带单飞，重入安全）。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.debug(
                "condition watcher: no running loop, skip trigger source=%s key=%s",
                source,
                key,
            )
            return 0
        try:
            loop.create_task(self._scheduler.run_scheduler_tick())
        except Exception:  # noqa: BLE001 — 触发失败不得拖垮 watcher
            logger.warning(
                "condition watcher: trigger failed source=%s key=%s",
                source,
                key,
                exc_info=True,
            )
            return 0
        logger.info(
            "condition watcher: early tick triggered (source=%s key=%s)",
            source,
            key,
        )
        return 1

    # ── 两个事件源 ──────────────────────────────────────────────

    async def watch_once(self) -> int:
        """一轮 FILE 快照 diff。返回本轮触发的 tick 数（0 或 1）。"""
        try:
            goals = self._pending_conditional_goals()
        except Exception:  # noqa: BLE001 — 候选读取失败仅告警
            logger.warning("condition watcher: list pending failed", exc_info=True)
            return 0
        paths = self._file_paths(goals)
        if not paths:
            # 没有待观察的 FILE 条件：清空基线，等下次出现重新建立。
            self._file_snapshot = None
            return 0
        current: Dict[str, _FileState] = {}
        for path in paths:
            try:
                current[path] = self._stat_probe(path)
            except Exception:  # noqa: BLE001 — 单路径探针失败按不存在
                current[path] = (False, None)
        previous = self._file_snapshot
        self._file_snapshot = current
        if previous is None:
            # 首轮只建基线，不触发（旧状态不是事件）。
            return 0
        changed = [
            path
            for path, state in current.items()
            if path in previous and previous[path] != state
        ]
        triggered = 0
        for path in changed:
            triggered += self._trigger("file", path)
        return min(triggered, 1)

    def notify_task_succeeded(self, task_id: str) -> int:
        """TASK 条件事件：有匹配的 PENDING conditional 目标即触发 tick。"""
        target = str(task_id or "").strip()
        if not target:
            return 0
        try:
            goals = self._pending_conditional_goals()
        except Exception:  # noqa: BLE001 — 候选读取失败仅告警
            logger.warning("condition watcher: list pending failed", exc_info=True)
            return 0
        if target not in self._task_ids(goals):
            return 0
        return self._trigger("task", target)

    # ── 主循环 ──────────────────────────────────────────────────

    async def run(self) -> None:
        """常驻轮询循环（由 start_condition_watcher 调度为后台 task）。"""
        logger.info(
            "goal condition watcher loop started (poll_interval=%.1fs)",
            self.poll_interval,
        )
        while not self._stopped:
            try:
                await self.watch_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — 循环绝不因单轮异常退出
                logger.warning("condition watcher: watch_once failed", exc_info=True)
            await asyncio.sleep(self.poll_interval)

    def stop(self) -> None:
        self._stopped = True


# ── 模块级单例接线（main.py / scheduler.py 入口）────────────────────────

_watcher: Optional[GoalConditionWatcher] = None
_watcher_task: Optional[asyncio.Task] = None


def start_condition_watcher(
    scheduler: Any,
    loop: Optional[asyncio.AbstractEventLoop] = None,
    poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
) -> Optional[GoalConditionWatcher]:
    """启动全局 watcher（幂等）。``SAGE_GOAL_CONDITION_WATCHER=0`` 禁用。"""
    global _watcher, _watcher_task
    if os.environ.get(CONDITION_WATCHER_ENV, "1").strip() == "0":
        logger.info("condition watcher disabled via %s=0", CONDITION_WATCHER_ENV)
        return None
    if _watcher is not None:
        return _watcher
    watcher = GoalConditionWatcher(scheduler, poll_interval=poll_interval)
    try:
        active_loop = loop or asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("condition watcher: no event loop available; not started")
        return None
    _watcher = watcher
    _watcher_task = active_loop.create_task(watcher.run())
    return watcher


def stop_condition_watcher() -> None:
    """停止全局 watcher（测试 / 关闭路径）。"""
    global _watcher, _watcher_task
    task = _watcher_task
    _watcher = None
    _watcher_task = None
    if task is not None and not task.done():
        task.cancel()


def notify_task_succeeded(task_id: str) -> int:
    """全局入口：定时任务成功事件（``scheduler._record_run`` 调用，fail-open）。"""
    watcher = _watcher
    if watcher is None:
        return 0
    try:
        return watcher.notify_task_succeeded(task_id)
    except Exception:  # noqa: BLE001 — 通知失败不得影响任务记录
        logger.warning(
            "condition watcher: notify_task_succeeded failed (ignored) task_id=%s",
            task_id,
            exc_info=True,
        )
        return 0
