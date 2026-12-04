"""Goal ↔ TaskRunLedger 桥接 helper（TEC v2 B3）。

把 goal ``execute_round()`` 的 ledger 接线逻辑抽到独立模块，
让 ``goal_service.py`` 守住架构棘轮 cap。

所有 ledger 调用 wrap try/except：ledger 不可用时仅记 debug 日志，
不阻断目标执行。

调用方：``backend.services.goal_service.GoalService.execute_round()``。
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)


def bridge_begin_round(
    goal_id: str,
    goal_name: str,
    session_id: Optional[str],
) -> Optional[str]:
    """在 ``task_run_ledger`` 记录本轮 goal 执行开始；ledger 不可用时返回 None。

    Args:
        goal_id: 目标 ID（用于追溯）
        goal_name: 目标名称（人类可读）
        session_id: 关联会话 ID（可空）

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
            TaskKind.GOAL,
            goal_name or goal_id,
            session_id=session_id,
        )
    except Exception:  # noqa: BLE001 — ledger 故障不得阻断目标执行
        logger.debug("goal ledger begin failed", exc_info=True)
        return None


def bridge_finish_round(
    ledger_run_id: Optional[str],
    *,
    error: Optional[str],
    tokens_used: Optional[int],
    seconds_used: Optional[float],
) -> None:
    """在 ``task_run_ledger`` 记录本轮 goal 执行终态；ledger 不可用时静默降级。

    Args:
        ledger_run_id: ``bridge_begin_round`` 返回的 run_id；None 表示 ledger 未启用
        error: 错误信息；None 表示成功
        tokens_used: 本轮 token 消耗
        seconds_used: 本轮耗时（秒）
    """
    if ledger_run_id is None:
        return
    try:
        from backend.services.task_core import TaskState
        from backend.services.task_core.run_ledger import get_task_run_ledger

        ledger = get_task_run_ledger()
        if ledger is None:
            return
        if error is None:
            ledger.finish(
                ledger_run_id,
                TaskState.COMPLETED,
                tokens_used=tokens_used,
                seconds_used=seconds_used,
            )
        else:
            ledger.fail(
                ledger_run_id,
                error,
                tokens_used=tokens_used,
                seconds_used=seconds_used,
            )
    except Exception:  # noqa: BLE001 — ledger 故障不得阻断目标执行
        logger.debug("goal ledger finish failed", exc_info=True)
