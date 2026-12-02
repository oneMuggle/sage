# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容
"""v24：任务认领列 + 通知 Outbox（TEC M0.1）。

对标 ZCode ``BEGIN IMMEDIATE`` + ``claim_running 0→1`` 单飞认领：
- ``autonomous_goals`` / ``scheduled_tasks`` 各加 ``claim_running`` /
  ``claimed_at`` / ``lease_expires_at`` 三列，支撑 SQL 级独占认领 + lease 心跳。
- 新建 ``notification_outbox`` 表，替换进程内 deque（G7 止血）：
  终态通知持久化到 SQLite，Electron 通过 pull + 回执 ``delivered_at`` 消费，
  进程重启不再丢失未投递通知。

幂等：PRAGMA table_info 检查列存在性；CREATE TABLE IF NOT EXISTS。
"""

from __future__ import annotations

from typing import Any


def _v24_task_claim_columns_and_outbox(conn: Any) -> None:
    """Add claim columns to goal/task tables; create notification_outbox."""
    cursor = conn.cursor()

    # ── autonomous_goals: claim columns ───────────────────────────────
    cursor.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='autonomous_goals'"
    )
    if cursor.fetchone():
        cursor.execute("PRAGMA table_info(autonomous_goals)")
        goal_cols = {row["name"] for row in cursor.fetchall()}
        if "claim_running" not in goal_cols:
            cursor.execute(
                "ALTER TABLE autonomous_goals "
                "ADD COLUMN claim_running INTEGER NOT NULL DEFAULT 0"
            )
        if "claimed_at" not in goal_cols:
            cursor.execute(
                "ALTER TABLE autonomous_goals ADD COLUMN claimed_at TEXT"
            )
        if "lease_expires_at" not in goal_cols:
            cursor.execute(
                "ALTER TABLE autonomous_goals ADD COLUMN lease_expires_at TEXT"
            )

    # ── scheduled_tasks: claim columns ────────────────────────────────
    cursor.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='scheduled_tasks'"
    )
    if cursor.fetchone():
        cursor.execute("PRAGMA table_info(scheduled_tasks)")
        sched_cols = {row["name"] for row in cursor.fetchall()}
        if "claim_running" not in sched_cols:
            cursor.execute(
                "ALTER TABLE scheduled_tasks "
                "ADD COLUMN claim_running INTEGER NOT NULL DEFAULT 0"
            )
        if "claimed_at" not in sched_cols:
            cursor.execute(
                "ALTER TABLE scheduled_tasks ADD COLUMN claimed_at TEXT"
            )
        if "lease_expires_at" not in sched_cols:
            cursor.execute(
                "ALTER TABLE scheduled_tasks ADD COLUMN lease_expires_at TEXT"
            )

    # ── notification_outbox 表 ────────────────────────────────────────
    # 替代 background_notifications + goal_notifications 进程内 deque。
    # kind: 'background_task' | 'goal' | 'evolution_task'
    # payload: JSON（含 title/body/shell_id/goal_id/status/exit_code 等）
    # delivered_at IS NULL → 未投递；非 NULL → 已投递（回执时间戳）。
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS notification_outbox (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            delivered_at TEXT,
            attempts INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_notification_outbox_pending "
        "ON notification_outbox(delivered_at) "
        "WHERE delivered_at IS NULL"
    )

    conn.commit()
