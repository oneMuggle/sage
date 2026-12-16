# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v49：project_profile 软失效与取代链列。

为项目画像补齐与 user_profile / 持久记忆一致的时间有效区字段：
`invalidated_at`（软失效时间戳）与 `supersedes_id`（新行指向被取代旧行）。
幂等：PRAGMA 判列后再 ALTER。
"""

from __future__ import annotations

from typing import Any


def _table_exists(cursor: Any, table: str) -> bool:
    cursor.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
    )
    return cursor.fetchone() is not None


def _add_column(cursor: Any, table: str, column: str, ddl: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    columns = {row["name"] for row in cursor.fetchall()}
    if column not in columns:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _v49_project_profile_soft_invalidation(conn: Any) -> None:
    cursor = conn.cursor()
    if not _table_exists(cursor, "project_profile"):
        return
    _add_column(
        cursor,
        "project_profile",
        "invalidated_at",
        "invalidated_at INTEGER DEFAULT 0",
    )
    _add_column(cursor, "project_profile", "supersedes_id", "supersedes_id TEXT")
    conn.commit()
