# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容
"""会话级用量账目累加（2026-12-27，会话 0129a189 P1-3）。

``usage_events`` 每步落库一条，但 ``sessions.total_tokens / total_cost``
两列从未被累加（恒 0）——会话列表/导出/账目视图读到的都是空账。本模块在
``UsageTracker._persist`` 落库之后同步执行一条 UPDATE 累加；独立 fail-open：
任何失败只记 debug，不影响用量落库与聊天主流程。

``total_cost`` 口径（review M4）：按**已知成本**累加——``cost_usd=None``
（模型无价目）按 0 计，初始 NULL 首次累加后写为已知成本之和（与
``usage_daily_rollups`` 的 NULL=未知 语义不同：会话行仅用 0 表示"无已知成本"）。
跨事务容忍：usage_events 提交后本 UPDATE 失败只丢当次累加（fail-open），
历史会话账目不回填。
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)


def accumulate_session_usage(
    session_id: Optional[str],
    total_tokens: int,
    cost_usd: Optional[float],
) -> None:
    """把一次用量累加进 ``sessions.total_tokens / total_cost``（fail-open）。

    ``session_id`` 为空（未归因用量）直接返回；会话行不存在时 UPDATE 0 行、
    无副作用；任何异常只记 debug。
    """
    if not session_id:
        return
    try:
        from backend.data.database import _SQLITE_LOCK, get_database

        with _SQLITE_LOCK:
            conn = get_database().get_connection()
            conn.execute(
                "UPDATE sessions SET total_tokens = COALESCE(total_tokens, 0) + ?,"
                " total_cost = COALESCE(total_cost, 0) + COALESCE(?, 0)"
                " WHERE id = ?",
                (int(total_tokens or 0), cost_usd, session_id),
            )
            conn.commit()
    except Exception as exc:  # noqa: BLE001 — 账目增强 fail-open，不影响用量落库
        logger.debug("sessions 账目累加跳过: %s", exc)


__all__ = ["accumulate_session_usage"]
