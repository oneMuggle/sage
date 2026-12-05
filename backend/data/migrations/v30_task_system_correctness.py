# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v30：任务系统正确性修复所需字段。

- ``autonomous_goals``：``trigger_mode`` / ``execution_conditions`` /
  ``block_reason`` 落库。此前这些字段只存在内存模型里，目标重新加载后
  CONDITIONAL 模式退化为 IMMEDIATE，条件触发实际不生效。
- ``off_peak_tasks``：``next_retry_at``（失败退避后可再次被 claim 的时间）
  与 ``result_session_id``（``resume_session=False`` 时新会话执行的会话 ID）。

幂等：PRAGMA table_info 检查列存在性（同 v24 风格）。
"""

from __future__ import annotations

from typing import Any


def _add_column(cursor: Any, table: str, column: str, ddl: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    columns = {row["name"] for row in cursor.fetchall()}
    if column not in columns:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _v30_task_system_correctness(conn: Any) -> None:
    cursor = conn.cursor()

    # ── autonomous_goals：触发模式 / 执行条件 / 阻塞原因 ────────────────
    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='autonomous_goals'"
    )
    if cursor.fetchone():
        _add_column(
            cursor,
            "autonomous_goals",
            "trigger_mode",
            "trigger_mode TEXT NOT NULL DEFAULT 'immediate'",
        )
        _add_column(
            cursor,
            "autonomous_goals",
            "execution_conditions",
            "execution_conditions TEXT NOT NULL DEFAULT '[]'",
        )
        _add_column(
            cursor,
            "autonomous_goals",
            "block_reason",
            "block_reason TEXT",
        )

    # ── off_peak_tasks：退避时间 / 结果会话 ────────────────────────────
    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='off_peak_tasks'"
    )
    if cursor.fetchone():
        _add_column(
            cursor,
            "off_peak_tasks",
            "next_retry_at",
            "next_retry_at TEXT",
        )
        _add_column(
            cursor,
            "off_peak_tasks",
            "result_session_id",
            "result_session_id TEXT",
        )

    conn.commit()
