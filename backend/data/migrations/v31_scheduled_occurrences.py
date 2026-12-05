# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v31：定时任务 occurrence（槽位）账本。

- 新建 ``scheduled_occurrences``：以 ``run_id = task_id:scheduled_at`` 为主键，
  记录每个计划触发槽位的 status / attempt / error。用于槽位级 at-most-once：
  completed/skipped/missed/unknown 的槽位永不重跑；失败重试沿用同一槽位仅
  attempt 递增。
- ``scheduled_tasks`` 增加 ``pending_occurrence_run_id`` /
  ``pending_occurrence_scheduled_at``：失败退避重试跨重启仍归属原槽位。

幂等：CREATE TABLE IF NOT EXISTS + PRAGMA table_info 判列。
"""

from __future__ import annotations

from typing import Any


def _add_column(cursor: Any, table: str, column: str, ddl: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    columns = {row["name"] for row in cursor.fetchall()}
    if column not in columns:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _v31_scheduled_occurrences(conn: Any) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scheduled_occurrences (
            run_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            scheduled_at INTEGER NOT NULL,
            status TEXT NOT NULL CHECK(status IN
                ('claimed','running','completed','failed','missed','skipped','unknown')),
            attempt INTEGER NOT NULL DEFAULT 0,
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            finished_at TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_scheduled_occurrences_task "
        "ON scheduled_occurrences(task_id, scheduled_at DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_scheduled_occurrences_status "
        "ON scheduled_occurrences(status)"
    )

    cursor = conn.cursor()
    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='scheduled_tasks'"
    )
    if cursor.fetchone():
        _add_column(
            cursor,
            "scheduled_tasks",
            "pending_occurrence_run_id",
            "pending_occurrence_run_id TEXT",
        )
        _add_column(
            cursor,
            "scheduled_tasks",
            "pending_occurrence_scheduled_at",
            "pending_occurrence_scheduled_at INTEGER",
        )

    conn.commit()
