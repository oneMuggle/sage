# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v41：定时任务 per-job 时区（S9）。

``scheduled_tasks`` 增加 ``timezone`` 列（IANA 名 / ``'local'`` /
``'UTC'``；NULL 表示沿用服务本地时区，存量行为不变）。next_run 计算与
APScheduler CronTrigger 均按该时区墙钟语义执行；DST 重复时刻取更早候选，
缺失时刻跳过。

幂等：PRAGMA table_info 判列后再 ALTER。
"""

from __future__ import annotations

from typing import Any


def _add_column(cursor: Any, table: str, column: str, ddl: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    columns = {row["name"] for row in cursor.fetchall()}
    if column not in columns:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _v41_scheduled_task_timezone(conn: Any) -> None:
    cursor = conn.cursor()

    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='scheduled_tasks'"
    )
    if cursor.fetchone():
        _add_column(cursor, "scheduled_tasks", "timezone", "timezone TEXT")

    conn.commit()
