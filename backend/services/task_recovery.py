"""崩溃恢复扫描（TEC M0.5，G2 止血）。

对标 ZCode ``recoverInterrupted()`` app 单例：
进程启动时扫描 SQLite 中处于 RUNNING 但实际已无对应 ``asyncio.Task``
持有的目标，将其回退到 PENDING（释放 claim），避免目标因进程崩溃
永久卡死在 RUNNING。

两种恢复条件：
1. **lease 过期**：``lease_expires_at < utc_now()`` — 执行进程已死或长时间无心跳
2. **进程内孤儿**：``claim_running=1`` 但 ``_active_loop_tasks`` 中无对应 task
   — 进程内协程意外取消但未触发 finally 释放

两者都调用 ``GoalRepository.reset_running_to_pending()``。

定时任务（``scheduled_tasks``）同构处理：它没有 PENDING/RUNNING 状态机，
只有 SQL 认领租约；进程崩溃时 ``SchedulerService._fire`` 的 finally 不会
执行，认领会残留 —— 由 ``recover_interrupted_scheduled_tasks()`` 在租约
过期后释放。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Dict, Optional, Set

from backend.data.database import get_database
from backend.data.goal_repository import GoalRepository
from backend.services.scheduler_repository import ScheduledTaskRepository

logger = logging.getLogger(__name__)

#: 当前进程内正在执行的目标 ID → asyncio.Task 映射。
#: ``goal_service._execute_loop`` 在启动/结束时更新此字典。
_active_loop_tasks: Dict[str, asyncio.Task] = {}


def register_loop_task(goal_id: str, task: asyncio.Task) -> None:
    """注册执行循环 task（goal_service 在 asyncio.create_task 后调用）。"""
    _active_loop_tasks[goal_id] = task


def unregister_loop_task(goal_id: str) -> None:
    """注销执行循环 task（_execute_loop finally 块调用）。"""
    _active_loop_tasks.pop(goal_id, None)


def get_active_goal_ids() -> Set[str]:
    """返回当前进程内持有活跃 task 的目标 ID 集合。"""
    return set(_active_loop_tasks.keys())


def recover_interrupted_goals(
    goal_repo: Optional[GoalRepository] = None,
) -> int:
    """扫描并恢复卡死的 RUNNING 目标。

    返回本次恢复（回退到 PENDING）的目标数量。
    应在后端启动时调用一次（main.py startup hook）。
    """
    repo = goal_repo or GoalRepository()
    recovered = 0
    recovered_ids: Set[str] = set()

    # 1. lease 过期扫描
    expired = repo.find_expired_claims()
    for goal in expired:
        if repo.reset_running_to_pending(goal.id):
            logger.warning(
                "Recovered lease-expired goal %s (lease_expires_at passed)",
                goal.id,
            )
            recovered += 1
            recovered_ids.add(goal.id)

    # 2. 进程内孤儿扫描（当前进程刚启动，_active_loop_tasks 为空，
    #    所有 claim_running=1 的都是孤儿）
    active_ids = get_active_goal_ids()
    orphans = repo.find_orphaned_running(active_ids)
    for goal in orphans:
        if goal.id in recovered_ids:
            continue  # 已被上一步处理
        if repo.reset_running_to_pending(goal.id):
            logger.warning(
                "Recovered orphaned goal %s (no active asyncio.Task)",
                goal.id,
            )
            recovered += 1
            recovered_ids.add(goal.id)

    if recovered > 0:
        logger.info("Task recovery: restored %d goal(s) to PENDING", recovered)
    return recovered


def recover_interrupted_scheduled_tasks(
    scheduler_repo: Optional[ScheduledTaskRepository] = None,
) -> int:
    """回收租约过期的定时任务认领（TEC M0.4）。

    定时任务没有状态机，只有 claim 租约：进程崩溃时 ``_fire`` 的 finally
    不会执行，认领会一直残留 —— 该任务将永远无法被再次触发。租约过期后
    在此释放认领。

    返回本次释放的认领数量。
    """
    repo = scheduler_repo or ScheduledTaskRepository(get_database())
    recovered = 0
    for task_id in repo.find_expired_claims():
        if repo.reset_claim(task_id):
            logger.warning(
                "Recovered lease-expired scheduled task %s (lease_expires_at passed)",
                task_id,
            )
            recovered += 1
    if recovered > 0:
        logger.info(
            "Task recovery: released %d scheduled task claim(s)", recovered
        )
    return recovered
