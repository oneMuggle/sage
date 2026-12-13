# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v33：Off-Peak 任务优先级。

``off_peak_tasks`` 增加 ``priority INTEGER NOT NULL DEFAULT 0``。调度器按
``priority DESC, created_at ASC`` 取候选，再按会话轮转认领；数值范围
（当前 -10..10）由 API/工具层校验，存储层只保证整数。
"""

from __future__ import annotations

from typing import Any


def _v33_off_peak_priority(conn: Any) -> None:
    cursor = conn.cursor()
    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='off_peak_tasks'"
    )
    if cursor.fetchone():
        cursor.execute("PRAGMA table_info(off_peak_tasks)")
        columns = {row["name"] for row in cursor.fetchall()}
        if "priority" not in columns:
            cursor.execute(
                "ALTER TABLE off_peak_tasks "
                "ADD COLUMN priority INTEGER NOT NULL DEFAULT 0"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_off_peak_priority "
            "ON off_peak_tasks(status, priority DESC, created_at ASC)"
        )
    conn.commit()
