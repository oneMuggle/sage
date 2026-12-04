"""只读诊断聚合（TEC v2 G7）：回答"为什么没跑"。

聚合 ``SchedulerService`` 内存态（misfire 跳过计数、claim 失败计数、
下次 fire 列表）与 ``notification_outbox`` 持久化未投递通知数。

**只读**：不涉及执行路径、不修改任何状态。不返回 prompt / content 等
任务载荷，避免信息泄漏。

调用方：``GET /api/v1/scheduled/doctor`` 端点（``backend.api.scheduled_router``）。
"""

from __future__ import annotations

import logging
from typing import Any, Dict

logger = logging.getLogger(__name__)


def get_snapshot() -> Dict[str, Any]:
    """聚合 scheduler 诊断快照 + outbox 未投递通知统计。

    Returns:
        诊断字典，包含：
        - scheduler 启动状态、executor 注入状态、任务总数/启用/禁用
        - APScheduler 作业数
        - 最近 misfire 跳过列表（环形缓冲 50 条）
        - 最近 SQL 认领失败列表（环形缓冲 50 条）
        - 接下来 24h 内将 fire 的任务
        - outbox 总未投递数 + 按 kind 分组计数

    Raises:
        不抛异常：scheduler 未启动时降级为空快照；outbox 不可用时降级为 0 计数。
    """
    # 1) Scheduler 快照
    scheduler_snapshot: Dict[str, Any] = _get_scheduler_snapshot()

    # 2) Outbox 统计（只读，不 drain）
    outbox_stats = _get_outbox_stats()

    return {
        **scheduler_snapshot,
        **outbox_stats,
    }


def _get_scheduler_snapshot() -> Dict[str, Any]:
    """获取 scheduler 诊断快照；scheduler 未启动时返回降级空快照。"""
    try:
        from backend.services.scheduler import get_scheduler_service

        svc = get_scheduler_service()
        if svc is None:
            return _empty_scheduler_snapshot("scheduler not initialized")
        return svc.get_doctor_snapshot()
    except Exception as exc:  # noqa: BLE001 — 诊断端点不得因内部错误崩溃
        logger.warning("scheduler snapshot failed: %s", exc, exc_info=True)
        return _empty_scheduler_snapshot(str(exc))


def _empty_scheduler_snapshot(reason: str) -> Dict[str, Any]:
    """scheduler 不可用时的降级空快照。"""
    return {
        "scheduler_started": False,
        "scheduler_error": reason,
        "executor_injected": False,
        "total_tasks": 0,
        "enabled_tasks": 0,
        "disabled_tasks": 0,
        "apscheduler_jobs": 0,
        "misfire_log": [],
        "claim_failures": [],
        "next_fires": [],
    }


def _get_outbox_stats() -> Dict[str, Any]:
    """获取 outbox 未投递通知统计；outbox 不可用时降级为 0 计数。"""
    try:
        from backend.services.notification_outbox import (
            pending_count,
            pending_counts_by_kind,
        )

        return {
            "outbox_pending": pending_count(),
            "outbox_kinds": pending_counts_by_kind(),
        }
    except Exception as exc:  # noqa: BLE001 — 诊断端点不得因内部错误崩溃
        logger.warning("outbox stats failed: %s", exc, exc_info=True)
        return {
            "outbox_pending": 0,
            "outbox_kinds": {
                "goal": 0,
                "background_task": 0,
                "evolution_task": 0,
                "scheduled_task": 0,
                "off_peak_task": 0,
            },
        }
