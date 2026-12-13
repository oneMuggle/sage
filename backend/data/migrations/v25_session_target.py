# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v25：会话目标续跑表 ``session_target``（TEC M1.1）。

对标 ZCode ``continueActiveTargetIfIdle`` / deepseek ``goal-round-driver``：
把"某会话是否还有在续跑的目标"从进程内存下沉到 SQLite，实现跨重启可见，
并用会话级 ``claim_running 0→1`` 单飞认领保证同一会话同一时刻只有一轮
续跑在跑（用户手动回合优先，驱动让路）。

字段语义：
- ``phase``：durable 续跑相位（active/paused/blocked/complete），进程重启可见；
  与 Driver 进程内的 ``armed``（是否被显式 resume 授权）分离（D2）。
- ``consecutive_blocked``：连续被判定"未完成但不推进"的轮数（M2 Verifier 闸门用）。
- ``claim_running`` / ``claimed_at`` / ``lease_expires_at``：会话级单飞认领 + lease 心跳。

幂等：CREATE TABLE / INDEX IF NOT EXISTS。
"""

from __future__ import annotations

from typing import Any


def _v25_session_target(conn: Any) -> None:
    """Create session_target table for goal continuation (TEC M1)."""
    cursor = conn.cursor()

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS session_target (
            session_id TEXT PRIMARY KEY,
            goal_id TEXT NOT NULL,
            phase TEXT NOT NULL DEFAULT 'active',
            consecutive_blocked INTEGER NOT NULL DEFAULT 0,
            last_continued_at TEXT,
            claim_running INTEGER NOT NULL DEFAULT 0,
            claimed_at TEXT,
            lease_expires_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_session_target_goal "
        "ON session_target(goal_id)"
    )

    conn.commit()
