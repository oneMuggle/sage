"""只读诊断聚合（TEC v2 G7）：回答"为什么没跑"。

聚合 ``SchedulerService`` 内存态（misfire 跳过计数、claim 失败计数、
下次 fire 列表）与 ``notification_outbox`` 持久化未投递通知数。

**只读**：不涉及执行路径、不修改任何状态。不返回 prompt / content 等
任务载荷，避免信息泄漏。

调用方：``GET /api/v1/scheduled/doctor`` 端点（``backend.api.scheduled_router``）。
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

#: 用于检测 error 字段是否可能泄漏任务载荷的子串（小写匹配）。
_PAYLOAD_LEAK_PATTERNS = re.compile(r"prompt|content", re.IGNORECASE)
#: error 字段最大长度（截断防止超长异常栈占满响应）。
_ERROR_MAX_LEN = 100


def get_snapshot() -> Dict[str, Any]:
    """聚合 scheduler 诊断快照 + outbox 未投递通知统计 + ledger 衍生统计（B2 T7）。

    Returns:
        诊断字典，包含：
        - scheduler 启动状态、executor 注入状态、任务总数/启用/禁用
        - APScheduler 作业数
        - 最近 misfire 跳过列表（环形缓冲 50 条）
        - 最近 SQL 认领失败列表（环形缓冲 50 条）
        - 接下来 24h 内将 fire 的任务
        - outbox 总未投递数 + 按 kind 分组计数
        - 连续失败计数 + 当前运行中任务 ID（B2 T7）
        - ledger 最近运行 + 孤儿计数 + 按 kind 计数 + 平均耗时（B2 T7）

    Raises:
        不抛异常：scheduler 未启动时降级为空快照；outbox/ledger 不可用时降级为 0 计数。
    """
    # 1) Scheduler 快照
    scheduler_snapshot: Dict[str, Any] = _get_scheduler_snapshot()

    # 2) Outbox 统计（只读，不 drain）
    outbox_stats = _get_outbox_stats()

    # 3) Ledger 衍生统计（B2 T7）
    ledger_stats = get_ledger_stats()

    return {
        **scheduler_snapshot,
        **outbox_stats,
        **ledger_stats,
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
        # B2 T7
        "consecutive_failures_snapshot": {},
        "currently_running": [],
        # Phase 1：occurrence 槽位账本（scheduler 未初始化时为空）
        "recent_occurrences": [],
        "occurrence_status_counts": {},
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


def sanitize_run_record(record: Any) -> Dict[str, Any]:
    """把 ``TaskRunRecord`` 转成前端友好的 dict，并对 ``error`` 字段脱敏。

    脱敏策略：
    - ``error`` 截断到 ``_ERROR_MAX_LEN`` 字符；
    - 若截断后仍含 ``prompt`` / ``content`` 子串，整段替换为 ``"[redacted]"``；
    - 满足 ``test_scheduler_doctor.py`` 的 no-payload 约束。
    """
    data: Dict[str, Any] = {
        "id": record.id,
        "task_kind": record.task_kind,
        "task_name": record.task_name,
        "state": record.state,
        "started_at": record.started_at,
        "ended_at": record.ended_at,
        "tokens_used": record.tokens_used,
        "seconds_used": record.seconds_used,
        "session_id": record.session_id,
        "created_at": record.created_at,
    }
    error_raw = record.error or ""
    truncated = error_raw[:_ERROR_MAX_LEN]
    if _PAYLOAD_LEAK_PATTERNS.search(truncated):
        data["error"] = "[redacted]"
    else:
        data["error"] = truncated or None
    return data


def _empty_ledger_stats() -> Dict[str, Any]:
    """ledger 不可用时的降级空结构。"""
    return {
        "ledger_recent_runs": [],
        "ledger_orphan_running_count": 0,
        "ledger_kind_counts": {},
        "ledger_avg_seconds": None,
    }


def get_ledger_stats() -> Dict[str, Any]:
    """ledger 衍生统计（B2 T7）；ledger 不可用时降级为空结构。

    返回字段：
    - ``ledger_recent_runs``：最近 10 条运行记录（已脱敏）
    - ``ledger_orphan_running_count``：滞留 ``'running'`` 行数
    - ``ledger_kind_counts``：按 task_kind 分组计数
    - ``ledger_avg_seconds``：已结束行的平均耗时秒数（无数据时 None）
    """
    try:
        from backend.services.task_core import TaskState
        from backend.services.task_core.run_ledger import get_task_run_ledger

        ledger = get_task_run_ledger()
        if ledger is None:
            return _empty_ledger_stats()

        recent = ledger.list_recent(limit=10)
        sanitized: List[Dict[str, Any]] = [sanitize_run_record(r) for r in recent]

        orphans = ledger.list_recent(limit=1000, state=TaskState.RUNNING)

        # 按 kind 分组计数（单条 SQL 聚合，避免 N+1）
        kind_counts: Dict[str, int] = {}
        all_runs = ledger.list_recent(limit=500)
        for run in all_runs:
            kind_counts[run.task_kind] = kind_counts.get(run.task_kind, 0) + 1

        # 已结束行的平均耗时
        finished_seconds = [
            r.seconds_used
            for r in all_runs
            if r.seconds_used is not None and r.seconds_used > 0
        ]
        avg_seconds = (
            sum(finished_seconds) / len(finished_seconds)
            if finished_seconds
            else None
        )

        return {
            "ledger_recent_runs": sanitized,
            "ledger_orphan_running_count": len(orphans),
            "ledger_kind_counts": kind_counts,
            "ledger_avg_seconds": round(avg_seconds, 2) if avg_seconds is not None else None,
        }
    except Exception as exc:  # noqa: BLE001 — 诊断端点不得因内部错误崩溃
        logger.warning("ledger stats failed: %s", exc, exc_info=True)
        return _empty_ledger_stats()
