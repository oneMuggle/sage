# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v37：目标验证器生命周期 + 目标计划版本（批次 2B）。

- ``goal_execution_rounds`` 增加 verifier 结果列：
  ``verifier_source`` / ``verifier_confidence`` / ``verifier_verdict`` /
  ``next_action`` / ``gap_fingerprint``，让每轮审计可回看而非只有 last verdict。
- 新建 ``goal_plan_revisions``：每次规划/重规划记录计划版本（G10），
  按 ``(goal_id, revision)`` 唯一，便于前端回看计划演进。

幂等：CREATE TABLE IF NOT EXISTS + PRAGMA table_info 判列。
"""

from __future__ import annotations

from typing import Any


def _add_column(cursor: Any, table: str, column: str, ddl: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    columns = {row["name"] for row in cursor.fetchall()}
    if column not in columns:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _v37_goal_verifier_plan_revisions(conn: Any) -> None:
    cursor = conn.cursor()
    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='goal_execution_rounds'"
    )
    if cursor.fetchone():
        _add_column(
            cursor, "goal_execution_rounds", "verifier_source",
            "verifier_source TEXT",
        )
        _add_column(
            cursor, "goal_execution_rounds", "verifier_confidence",
            "verifier_confidence REAL",
        )
        _add_column(
            cursor, "goal_execution_rounds", "verifier_verdict",
            "verifier_verdict TEXT",
        )
        _add_column(
            cursor, "goal_execution_rounds", "next_action", "next_action TEXT",
        )
        _add_column(
            cursor, "goal_execution_rounds", "gap_fingerprint",
            "gap_fingerprint TEXT",
        )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS goal_plan_revisions (
            goal_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            plan_json TEXT NOT NULL,
            reason TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (goal_id, revision)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_goal_plan_revisions_goal "
        "ON goal_plan_revisions(goal_id, revision DESC)"
    )
    conn.commit()
