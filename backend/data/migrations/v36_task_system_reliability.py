# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v36：任务系统可靠性批次（定时 / 闲时 / 后台 / 目标）。

- ``scheduled_tasks`` 增加 per-task misfire 覆盖：
  ``misfire_grace_ms`` / ``misfire_on_miss``（NULL 表示沿用全局策略）。
- ``off_peak_tasks`` 增加运行中认领租约与单次预算：
  ``claimed_at`` / ``claim_owner`` / ``lease_expires_at`` /
  ``max_runtime_seconds`` / ``max_tokens``。
- 新建 ``background_jobs``：JobRegistry 持久化快照，进程重启后残留
  RUNNING 作业可对账为 ``lost``，不再静默消失。
- ``autonomous_goals`` 增加 ``revision``（写回 CAS）与 ``boot_id``
  （进程世代；重启后不自动续跑）。

幂等：CREATE TABLE IF NOT EXISTS + PRAGMA table_info 判列。
"""

from __future__ import annotations

from typing import Any


def _add_column(cursor: Any, table: str, column: str, ddl: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    columns = {row["name"] for row in cursor.fetchall()}
    if column not in columns:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _v36_task_system_reliability(conn: Any) -> None:
    cursor = conn.cursor()

    # ── 定时任务：per-task misfire 覆盖 ──────────────────────────────
    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='scheduled_tasks'"
    )
    if cursor.fetchone():
        _add_column(
            cursor, "scheduled_tasks", "misfire_grace_ms",
            "misfire_grace_ms INTEGER",
        )
        _add_column(
            cursor, "scheduled_tasks", "misfire_on_miss",
            "misfire_on_miss TEXT",
        )

    # ── 闲时任务：运行中认领租约 + 单次预算 ────────────────────────
    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='off_peak_tasks'"
    )
    if cursor.fetchone():
        _add_column(
            cursor, "off_peak_tasks", "claimed_at", "claimed_at TEXT",
        )
        _add_column(
            cursor, "off_peak_tasks", "claim_owner", "claim_owner TEXT",
        )
        _add_column(
            cursor, "off_peak_tasks", "lease_expires_at",
            "lease_expires_at TEXT",
        )
        _add_column(
            cursor, "off_peak_tasks", "max_runtime_seconds",
            "max_runtime_seconds INTEGER",
        )
        _add_column(
            cursor, "off_peak_tasks", "max_tokens", "max_tokens INTEGER",
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_off_peak_lease "
            "ON off_peak_tasks(status, lease_expires_at)"
        )

    # ── 后台作业：持久化快照（重启后 lost 对账）────────────────────
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS background_jobs (
            job_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            label TEXT NOT NULL DEFAULT '',
            owner_session_id TEXT,
            boot_id TEXT,
            status TEXT NOT NULL CHECK(status IN
                ('pending','running','stopping','completed','failed',
                 'killed','lost')),
            started_at REAL NOT NULL,
            last_progress_at REAL,
            progress_reason TEXT,
            output_path TEXT,
            output_offset INTEGER NOT NULL DEFAULT 0,
            output_lossy INTEGER NOT NULL DEFAULT 0,
            result_summary TEXT,
            error TEXT,
            cause TEXT,
            notified INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_background_jobs_status "
        "ON background_jobs(status, updated_at)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_background_jobs_owner "
        "ON background_jobs(owner_session_id, status)"
    )

    # ── 自主目标：revision CAS + boot 世代 ──────────────────────────
    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='autonomous_goals'"
    )
    if cursor.fetchone():
        _add_column(
            cursor, "autonomous_goals", "revision",
            "revision INTEGER NOT NULL DEFAULT 1",
        )
        _add_column(
            cursor, "autonomous_goals", "boot_id", "boot_id TEXT",
        )
        _add_column(
            cursor, "autonomous_goals", "status_reason", "status_reason TEXT",
        )

    conn.commit()
