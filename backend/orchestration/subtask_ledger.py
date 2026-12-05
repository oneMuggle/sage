"""聊天子任务 ↔ TaskRunLedger 桥接（2026-12-04，编排闭环 M15）。

把 ``ChatDispatcher._run_subagent_impl`` 的一次子任务执行记入统一执行
账本 ``task_run_ledger``（task_kind=chat_subtask）。与
``backend/services/goal_ledger_bridge.py`` 同风格：所有调用 fail-open，
ledger 不可用时静默降级，绝不阻断子任务执行。

调用方：``backend/orchestration/chat_dispatcher.py``。
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)


def _ledger():
    from backend.services.task_core.run_ledger import get_task_run_ledger

    ledger = get_task_run_ledger()
    if ledger is None:
        raise RuntimeError("task_run_ledger 未初始化")
    return ledger


def _usage_tracker():
    from backend.services.usage_tracker import UsageTracker

    return UsageTracker()


def begin_subtask_ledger(
    run_id: str,
    task_id: str,
    session_id: Optional[str],
) -> Optional[str]:
    """记录子任务执行开始；ledger 不可用时返回 None。"""
    try:
        from backend.services.task_core import TaskKind

        ledger = _ledger()
        return ledger.begin(
            TaskKind.CHAT_SUBTASK,
            f"chat:{run_id}:{task_id}",
            session_id=session_id,
        )
    except Exception:  # noqa: BLE001 — ledger 故障不得阻断子任务
        logger.debug("chat subtask ledger begin failed", exc_info=True)
        return None


def finish_subtask_ledger(
    ledger_run_id: Optional[str],
    *,
    error: Optional[str],
    cancelled: bool,
    seconds_used: Optional[float] = None,
    tokens_used: Optional[int] = None,
) -> None:
    """记录子任务终态（completed/failed/cancelled）；ledger 不可用时静默降级。"""
    if ledger_run_id is None:
        return
    try:
        from backend.services.task_core import TaskState

        ledger = _ledger()
        if cancelled:
            ledger.finish(
                ledger_run_id,
                TaskState.CANCELLED,
                tokens_used=tokens_used,
                seconds_used=seconds_used,
            )
        elif error:
            ledger.fail(
                ledger_run_id,
                error,
                tokens_used=tokens_used,
                seconds_used=seconds_used,
            )
        else:
            ledger.finish(
                ledger_run_id,
                TaskState.COMPLETED,
                tokens_used=tokens_used,
                seconds_used=seconds_used,
            )
    except Exception:  # noqa: BLE001 — ledger 故障不得阻断子任务
        logger.debug("chat subtask ledger finish failed", exc_info=True)


def task_tokens(
    session_id: Optional[str], task_id: str, since_ts: float
) -> Optional[int]:
    """查询本任务累计 token（since_ts 秒级时间戳）；失败返回 None。"""
    if not session_id:
        return None
    try:
        tracker = _usage_tracker()
        return int(
            tracker.task_usage_since(session_id, task_id, int(since_ts * 1000))
        )
    except Exception:  # noqa: BLE001 — 用量查询失败不影响执行
        logger.debug("chat subtask token lookup failed", exc_info=True)
        return None
