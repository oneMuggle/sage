# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v40：通知 outbox 历史表（X2「最新事件 + 可选历史」）。

``notification_outbox`` 对相同 ``(kind, ref_id)`` 走确定性 id +
``INSERT OR REPLACE`` 覆盖，同一实体多次事件坍缩为一行。用户只能看到
最新状态，但排障（"为什么当时没看到通知"）需要被覆盖的旧事件留痕。

本迁移新增 ``notification_outbox_history``：每次覆盖前把旧行归档
（``superseded_at`` = 归档时间，``was_delivered`` = 覆盖时是否已投递）。
只增不阻塞主路径 —— 归档失败按 warning 降级，不影响通知投递。
行数上限由应用层 prune（保留最近 200 行）而不是迁移控制。

幂等：``CREATE TABLE IF NOT EXISTS`` + ``CREATE INDEX IF NOT EXISTS``。
"""

from __future__ import annotations

from typing import Any


def _v40_notification_outbox_history(conn: Any) -> None:
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS notification_outbox_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            outbox_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            superseded_at TEXT NOT NULL,
            was_delivered INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_outbox_history_outbox "
        "ON notification_outbox_history(outbox_id, id)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_outbox_history_kind "
        "ON notification_outbox_history(kind, id)"
    )
    conn.commit()
