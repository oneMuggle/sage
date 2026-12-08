"""任务系统健康聚合视图（批次 2E-X3）。

``GET /api/v1/tasks/health`` —— 只读聚合任务系统各域的运行时计数，
供诊断面板「任务系统健康」section 与 Electron 侧一次拉取展示：

- ``jobs``：后台作业各状态计数 + stalled/lost 与卡死作业明细
- ``off_peak``：闲时任务各状态计数 + 排队等待原因分布
- ``goals``：自主目标各状态计数 + 活跃目标的轮次/修订号
- ``scheduled``：定时任务 missed/expired 计数 + 槽位账本计数 + leader 租约
- ``notifications``：outbox 未投递通知总数与按 kind 分组

**只读**：不触发执行、不修改状态、不返回 prompt/content 等任务载荷。
每个域独立降级：某域不可用时该 section 返回 ``error`` 字段而非整体 500
（与 ``scheduler_doctor`` 的降级策略一致）。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from fastapi import APIRouter

from backend.utils.timezones import utc_now

logger = logging.getLogger(__name__)

router = APIRouter()

#: 卡死作业明细最多返回条数（健康视图保持轻量；完整列表走 /jobs）。
STALLED_JOBS_LIMIT = 10

#: 活跃目标明细最多返回条数。
ACTIVE_GOALS_LIMIT = 20

#: 各域列表拉取上限（计数足够用，避免全表扫描）。
DOMAIN_LIST_LIMIT = 200


@router.get("/tasks/health")
def tasks_health() -> Dict[str, Any]:
    """任务系统健康聚合快照（只读诊断，批次 2E-X3）。"""
    return {
        "generated_at": utc_now().isoformat(),
        "jobs": _jobs_health(),
        "off_peak": _off_peak_health(),
        "goals": _goals_health(),
        "scheduled": _scheduled_health(),
        "notifications": _notifications_health(),
    }


def _error_section(exc: Exception) -> Dict[str, Any]:
    """域级降级：记录错误但不让整个端点失败。"""
    logger.warning("tasks health section failed: %s", exc, exc_info=True)
    return {"available": False, "error": str(exc)}


def _jobs_health() -> Dict[str, Any]:
    """后台作业健康：各状态计数 + 卡死/丢失摘要。"""
    try:
        from backend.domain.job import JobStatus
        from backend.services.job_registry import get_job_registry

        snapshots = get_job_registry().list_jobs(None)
    except Exception as exc:  # noqa: BLE001 — 诊断端点不得因单域崩溃
        return _error_section(exc)

    counts = {status.value: 0 for status in JobStatus}
    for snapshot in snapshots:
        counts[snapshot.status.value] = (
            counts.get(snapshot.status.value, 0) + 1
        )
    stalled = [snapshot for snapshot in snapshots if snapshot.stalled]
    stalled_jobs: List[Dict[str, Any]] = [
        {
            "job_id": snapshot.job_id,
            "label": snapshot.label,
            "progress_age_s": snapshot.progress_age_s,
            "stall_reason": snapshot.stall_reason,
        }
        for snapshot in stalled[:STALLED_JOBS_LIMIT]
    ]
    return {
        "available": True,
        "total": len(snapshots),
        "counts_by_status": counts,
        "running": counts.get(JobStatus.RUNNING.value, 0),
        "queued": counts.get(JobStatus.PENDING.value, 0),
        "stalled": len(stalled),
        "lost": counts.get(JobStatus.LOST.value, 0),
        "stalled_jobs": stalled_jobs,
    }


def _off_peak_health() -> Dict[str, Any]:
    """闲时任务健康：各状态计数 + 排队等待原因分布。"""
    try:
        from backend.domain.off_peak import OffPeakStatus
        from backend.services.off_peak_service import get_off_peak_service

        service = get_off_peak_service()
        tasks = service.list_all_tasks(limit=DOMAIN_LIST_LIMIT)
    except Exception as exc:  # noqa: BLE001 — 诊断端点不得因单域崩溃
        return _error_section(exc)

    counts = {status.value: 0 for status in OffPeakStatus}
    queued = []
    for task in tasks:
        counts[task.status.value] = counts.get(task.status.value, 0) + 1
        if task.status is OffPeakStatus.QUEUED:
            queued.append(task)

    waiting_by_reason: Dict[str, int] = {}
    try:
        described = service.describe_tasks(queued)
    except Exception:  # noqa: BLE001 — 等待原因不可用时只报状态计数
        logger.debug("off-peak describe_tasks failed", exc_info=True)
        described = []
    for item in described:
        reason = item.get("wait_reason") or "unknown"
        waiting_by_reason[reason] = waiting_by_reason.get(reason, 0) + 1

    return {
        "available": True,
        "total": len(tasks),
        "counts_by_status": counts,
        "running": counts.get(OffPeakStatus.RUNNING.value, 0),
        "queued": counts.get(OffPeakStatus.QUEUED.value, 0),
        "waiting_by_reason": waiting_by_reason,
    }


def _goals_health() -> Dict[str, Any]:
    """自主目标健康：各状态计数 + 活跃目标轮次/修订摘要。"""
    try:
        from backend.data.goal_repository import GoalRepository
        from backend.domain.autonomous_goals import GoalStatus

        goals = GoalRepository().list_all(limit=DOMAIN_LIST_LIMIT)
    except Exception as exc:  # noqa: BLE001 — 诊断端点不得因单域崩溃
        return _error_section(exc)

    counts = {status.value: 0 for status in GoalStatus}
    active_statuses = {
        GoalStatus.PENDING,
        GoalStatus.RUNNING,
        GoalStatus.WAITING,
        GoalStatus.PAUSED,
        GoalStatus.BLOCKED,
    }
    active: List[Dict[str, Any]] = []
    for goal in goals:
        counts[goal.status.value] = counts.get(goal.status.value, 0) + 1
        if goal.status in active_statuses and len(active) < ACTIVE_GOALS_LIMIT:
            active.append(
                {
                    "goal_id": goal.id,
                    "name": goal.name,
                    "status": goal.status.value,
                    "current_round": goal.current_round,
                    "revision": goal.revision,
                    "status_reason": goal.status_reason,
                    "wait_on": goal.wait_on,
                }
            )
    return {
        "available": True,
        "total": len(goals),
        "counts_by_status": counts,
        "active": active,
    }


def _scheduled_health() -> Dict[str, Any]:
    """定时任务健康：missed/expired 计数 + 槽位账本计数 + leader 租约。"""
    section: Dict[str, Any] = {
        "available": False,
        "error": "scheduler not initialized",
        "total_tasks": 0,
        "enabled_tasks": 0,
        "missed": 0,
        "expired": 0,
        "occurrences": {},
        "leader": None,
    }
    try:
        from backend.services.scheduler import get_scheduler_service

        service = get_scheduler_service()
        if service is not None:
            tasks = service.list_tasks()
            section.update(
                {
                    "available": True,
                    "error": None,
                    "total_tasks": len(tasks),
                    "enabled_tasks": sum(1 for t in tasks if t.enabled),
                    "missed": sum(
                        1 for t in tasks if t.last_status == "missed"
                    ),
                    "expired": sum(
                        1 for t in tasks if t.last_status == "expired"
                    ),
                }
            )
            occurrence_repository = getattr(
                service, "_occurrence_repository", None
            )
            if occurrence_repository is not None:
                try:
                    section["occurrences"] = (
                        occurrence_repository.counts_by_status()
                    )
                except Exception:  # noqa: BLE001 — 账本不可用不影响计数
                    logger.debug("occurrence counts failed", exc_info=True)
    except Exception as exc:  # noqa: BLE001 — 诊断端点不得因单域崩溃
        logger.warning("tasks health scheduled section failed: %s", exc)
        section["error"] = str(exc)

    try:
        from backend.services.leader_lease import get_leader_lease

        section["leader"] = get_leader_lease().current_holder()
    except Exception:  # noqa: BLE001 — 租约不可用不影响任务计数
        logger.debug("leader lease snapshot failed", exc_info=True)
    return section


def _notifications_health() -> Dict[str, Any]:
    """通知 outbox 健康：未投递总数 + 按 kind 分组。"""
    try:
        from backend.services.notification_outbox import pending_counts_by_kind

        counts = pending_counts_by_kind()
    except Exception as exc:  # noqa: BLE001 — 诊断端点不得因单域崩溃
        return _error_section(exc)
    return {
        "available": True,
        "pending_total": sum(counts.values()),
        "counts_by_kind": counts,
    }
