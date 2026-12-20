# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v50：记忆双时间维 —— occurred_at / occurred_precision 列（M2，对标 Hindsight）。

``created_at`` 语义 = mentioned_at（何时被告知 / 学到）；新增
``occurred_at``（事件何时发生，毫秒 epoch，NULL=偏好/未知）与
``occurred_precision``（'day' | 'month' | 'year'）。两张持久层表同构。
幂等：PRAGMA 判列后再 ALTER。
"""

from __future__ import annotations

from typing import Any


def _add_column(cursor: Any, table: str, column: str, ddl: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    columns = {row["name"] for row in cursor.fetchall()}
    if column not in columns:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _v50_memory_occurred_at(conn: Any) -> None:
    cursor = conn.cursor()
    for table in ("memories_episodic", "memories_semantic"):
        _add_column(cursor, table, "occurred_at", "occurred_at INTEGER")
        _add_column(cursor, table, "occurred_precision", "occurred_precision TEXT")
    conn.commit()
