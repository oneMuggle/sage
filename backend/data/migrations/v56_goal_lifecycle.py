# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v56：目标生命周期 P0（提案/确认/验收闭环）。

``autonomous_goals`` 增加 5 列：

- ``contract``：完成契约五字段（outcome / verification / constraints /
  boundaries / stop_when，JSON）。
- ``require_acceptance``：完成判定满足后进入 AWAITING_ACCEPTANCE 等用户
  验收（0/1，默认 0 保持存量自动完成行为）。
- ``delivery_summary``：待验收时生成的确定性交付摘要（markdown 文本）。
- ``acceptance_feedback``：最近一次验收驳回反馈（注入下一轮请求，
  消费后清空）。
- ``approved_digest``：已确认目标定义的指纹（契约/检查点/门禁/描述/
  预算/时窗的 sha256 短串，P1 计划漂移护栏的基线）。

新表 ``goal_proposals``：对话侧 ``goal_draft`` 工具生成的立项提案——
``payload`` 为提案 JSON；``status`` ∈ ``pending`` / ``confirmed`` /
``dismissed``；确认后 ``created_goal_id`` 指向落库目标。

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


def _v56_goal_lifecycle(conn: Any) -> None:
    cursor = conn.cursor()
    if _table_exists(cursor, "autonomous_goals"):
        _add_column(cursor, "autonomous_goals", "contract", "contract TEXT")
        _add_column(
            cursor,
            "autonomous_goals",
            "require_acceptance",
            "require_acceptance INTEGER DEFAULT 0",
        )
        _add_column(
            cursor,
            "autonomous_goals",
            "delivery_summary",
            "delivery_summary TEXT",
        )
        _add_column(
            cursor,
            "autonomous_goals",
            "acceptance_feedback",
            "acceptance_feedback TEXT",
        )
        _add_column(
            cursor,
            "autonomous_goals",
            "approved_digest",
            "approved_digest TEXT",
        )

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS goal_proposals (
            id TEXT PRIMARY KEY,
            session_id TEXT,
            payload TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_goal_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT
        )
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_goal_proposals_status "
        "ON goal_proposals(status, created_at DESC)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_goal_proposals_session "
        "ON goal_proposals(session_id, created_at DESC)"
    )
    conn.commit()
