# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v45：目标运行时身份（批次 3D，G11–G15）。

``autonomous_goals`` 增加 4 列：

- ``recoverable_at``：``usage_limited`` 状态的可恢复时刻（ISO 时间，G12；
  调度器到期后自动回 PENDING）。
- ``progress_updated_at``：完成度最后变化时间（G13，进度提醒扫描依据）。
- ``progress_reminded_at``：上次进度提醒时间（G13，提醒去抖）。
- ``fresh_context``：Ralph fresh-context 重试开关（0/1，G14；开启后每轮
  只用不可变 objective + 上一轮结构化 handoff 组 prompt）。

``goal_execution_rounds`` 增加 1 列：

- ``heartbeat_at``：轮内运行心跳（G11；重启恢复时按最后心跳结算中断轮
  的时长，替代「整轮时长丢失」）。

新表 ``goal_operation_receipts``：mutation 幂等回执（G15）——``operation_id``
主键 + 请求指纹 + ``issued_at``（24h 发放窗口）。``response`` 为 NULL 表示
预占未回填（并发同 operationId 时 409 operation-in-progress）。

幂等：PRAGMA table_info 判列后再 ALTER；表用 IF NOT EXISTS。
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


def _v45_goal_runtime_identity(conn: Any) -> None:
    cursor = conn.cursor()

    if _table_exists(cursor, "autonomous_goals"):
        _add_column(cursor, "autonomous_goals", "recoverable_at", "recoverable_at TEXT")
        _add_column(
            cursor,
            "autonomous_goals",
            "progress_updated_at",
            "progress_updated_at TEXT",
        )
        _add_column(
            cursor,
            "autonomous_goals",
            "progress_reminded_at",
            "progress_reminded_at TEXT",
        )
        _add_column(
            cursor,
            "autonomous_goals",
            "fresh_context",
            "fresh_context INTEGER DEFAULT 0",
        )

    if _table_exists(cursor, "goal_execution_rounds"):
        _add_column(
            cursor, "goal_execution_rounds", "heartbeat_at", "heartbeat_at TEXT"
        )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS goal_operation_receipts (
            operation_id TEXT PRIMARY KEY,
            goal_id TEXT,
            action TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            issued_at TEXT NOT NULL,
            response TEXT
        )
        """
    )

    conn.commit()
