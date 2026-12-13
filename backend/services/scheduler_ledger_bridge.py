"""Scheduler ↔ TaskRunLedger 桥接 helper（TEC v2 B2）。

把 scheduler ``_fire()`` 的 advance-before-execute + ledger 接线逻辑
抽到独立模块，让 ``scheduler.py`` 守住架构棘轮 cap。

所有 ledger 调用都 wrap try/except：ledger 不可用（SQLite 锁/损坏/未初始化）
时仅记 debug 日志，不阻断任务执行。

调用方：``backend.services.scheduler.SchedulerService._fire()``。
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)


def bridge_begin_run(
    task_id: str,
    task_name: str,
    session_id: str,
) -> Optional[str]:
    """在 ``task_run_ledger`` 记录本次调度任务开始；ledger 不可用时返回 None。

    Args:
        task_id: 调度任务 ID（用于追溯）
        task_name: 任务名（人类可读）
        session_id: 关联会话 ID

    Returns:
        run_id: 新创建的 ledger 运行记录 ID；ledger 不可用时返回 None。
    """
    try:
        from backend.services.task_core import TaskKind
        from backend.services.task_core.run_ledger import get_task_run_ledger

        ledger = get_task_run_ledger()
        if ledger is None:
            return None
        return ledger.begin(
            TaskKind.SCHEDULED,
            task_name or task_id,
            session_id=session_id,
        )
    except Exception:  # noqa: BLE001 — ledger 故障不得阻断任务执行
        logger.debug("scheduler ledger begin failed", exc_info=True)
        return None


def bridge_finish_run(
    ledger_run_id: Optional[str],
    error: Optional[str],
    duration_ms: Optional[int],
) -> None:
    """在 ``task_run_ledger`` 记录本次调度任务终态；ledger 不可用时静默降级。

    Args:
        ledger_run_id: ``bridge_begin_run`` 返回的 run_id；None 表示 ledger 未启用
        error: 错误信息；None 表示成功
        duration_ms: 执行耗时（毫秒），透传给 ledger 的 ``seconds_used``
    """
    if ledger_run_id is None:
        return
    try:
        from backend.services.task_core import TaskState
        from backend.services.task_core.run_ledger import get_task_run_ledger

        ledger = get_task_run_ledger()
        if ledger is None:
            return
        seconds_used = duration_ms / 1000.0 if duration_ms is not None else None
        if error is None:
            ledger.finish(ledger_run_id, TaskState.COMPLETED, seconds_used=seconds_used)
        else:
            ledger.fail(ledger_run_id, error, seconds_used=seconds_used)
    except Exception:  # noqa: BLE001 — ledger 故障不得阻断任务执行
        logger.debug("scheduler ledger finish failed", exc_info=True)
