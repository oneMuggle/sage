# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v55：蜂巢群座位唤醒游标表（Agent Hive P1-8，2026-12-27）。

``hive_seat_cursors(room_id, seat_id, told_event_id, updated_at)``：
每个座位最后送达（唤醒/ack）到的群事件位置。唤醒判定按游标之后的发言
计算未读与定向唤醒；投递失败不推进游标（回滚本批未读）。
"""

from __future__ import annotations

from typing import Any


def _v55_hive_seat_cursors(conn: Any) -> None:
    """Create ``hive_seat_cursors`` table."""
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS hive_seat_cursors (
            room_id TEXT NOT NULL,
            seat_id TEXT NOT NULL,
            told_event_id TEXT,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY (room_id, seat_id)
        )
        """
    )
    conn.commit()


__all__ = ["_v55_hive_seat_cursors"]
