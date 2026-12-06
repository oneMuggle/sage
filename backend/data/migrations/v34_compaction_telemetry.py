# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v34：compaction_events 遥测扩展。

新增 ``duration_ms``（压缩耗时）、``failure_class``（失败异常类名）、
``layer_savings``（JSON，对象：层名 → 节省 token）。content-free 纪律不变。
"""

from __future__ import annotations

from typing import Any

_NEW_COLUMNS = (
    ("duration_ms", "INTEGER NOT NULL DEFAULT 0"),
    ("failure_class", "TEXT NOT NULL DEFAULT ''"),
    ("layer_savings", "TEXT NOT NULL DEFAULT '{}'"),
)


def _v34_compaction_telemetry(conn: Any) -> None:
    cursor = conn.cursor()
    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='compaction_events'"
    )
    if not cursor.fetchone():
        return
    cursor.execute("PRAGMA table_info(compaction_events)")
    columns = {row["name"] for row in cursor.fetchall()}
    for name, ddl in _NEW_COLUMNS:
        if name not in columns:
            cursor.execute(f"ALTER TABLE compaction_events ADD COLUMN {name} {ddl}")
    conn.commit()
