# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v42：闲时任务内容去重键 + 失败分类（O11 / O12）。

``off_peak_tasks`` 增加：

- ``dedupe_key``：``sha256(session_id + "\\n" + 规范化 prompt)``，
  规范化 = 去首尾空白 + 折叠内部空白。存量行在 Python 侧回填；
  新行由 ``create_off_peak_task`` 计算。索引 ``(dedupe_key, status)``
  支撑"同会话同内容在飞/排队合并"查询。
- ``failure_kind``：``'permanent'``（重试无意义，直接终态）/
  ``'dead_letter'``（重试耗尽）/ NULL（未失败或可重试）。

规范化逻辑与 ``backend.domain.off_peak.normalize_prompt`` 保持一致；
此处内联一份冻结副本，避免未来语义变更回溯改写历史迁移。

幂等：PRAGMA table_info 判列后再 ALTER。
"""

from __future__ import annotations

import hashlib
from typing import Any


def _add_column(cursor: Any, table: str, column: str, ddl: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    columns = {row["name"] for row in cursor.fetchall()}
    if column not in columns:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _dedupe_key(session_id: str, prompt: str) -> str:
    normalized = " ".join((prompt or "").split())
    material = f"{session_id}\n{normalized}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _v42_off_peak_dedupe_failure_kind(conn: Any) -> None:
    cursor = conn.cursor()

    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='off_peak_tasks'"
    )
    if not cursor.fetchone():
        return

    _add_column(cursor, "off_peak_tasks", "dedupe_key", "dedupe_key TEXT")
    _add_column(cursor, "off_peak_tasks", "failure_kind", "failure_kind TEXT")

    rows = cursor.execute(
        "SELECT task_id, session_id, prompt FROM off_peak_tasks "
        "WHERE dedupe_key IS NULL"
    ).fetchall()
    for row in rows:
        cursor.execute(
            "UPDATE off_peak_tasks SET dedupe_key = ? WHERE task_id = ?",
            (_dedupe_key(row["session_id"], row["prompt"]), row["task_id"]),
        )

    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_off_peak_dedupe_status "
        "ON off_peak_tasks(dedupe_key, status)"
    )

    conn.commit()
