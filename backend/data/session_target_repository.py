# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""会话目标续跑仓储（TEC M1）。

``SessionTargetRepository``：``session_target`` 表的 CRUD + 会话级单飞认领。

认领语义与 ``GoalRepository`` 的 goal 级认领同构（ZCode ``claim_running 0→1``）：
``try_claim`` 用 ``UPDATE ... WHERE claim_running = 0`` 做 CAS，rowcount=0 表示
同一会话已有另一轮续跑在跑 → 本次放弃。lease 到期后可被下一轮覆盖认领。
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta
from typing import List, Optional

from backend.data.database import get_database
from backend.domain.session_target import (
    PHASE_ACTIVE,
    SessionTarget,
)
from backend.utils.timezones import ensure_utc, utc_now

logger = logging.getLogger(__name__)


class SessionTargetRepository:
    """SQLite-backed session_target CRUD + 会话级认领"""

    def __init__(self) -> None:
        self.db = get_database()

    def upsert(
        self,
        session_id: str,
        goal_id: str,
        phase: str = PHASE_ACTIVE,
    ) -> SessionTarget:
        """创建或更新会话续跑绑定（重复 resume 幂等）。

        冲突时刷新 goal_id / phase 并把 consecutive_blocked 归零；``created_at``
        保持不变，``updated_at`` 刷新为当前时间。
        """
        now = utc_now().isoformat()
        conn = self.db.get_connection()
        conn.execute(
            """
            INSERT INTO session_target (
                session_id, goal_id, phase, consecutive_blocked,
                last_continued_at, claim_running, claimed_at, lease_expires_at,
                created_at, updated_at
            )
            VALUES (?, ?, ?, 0, NULL, 0, NULL, NULL, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                goal_id = excluded.goal_id,
                phase = excluded.phase,
                consecutive_blocked = 0,
                updated_at = excluded.updated_at
            """,
            (session_id, goal_id, phase, now, now),
        )
        conn.commit()
        target = self.get(session_id)
        if target is None:  # pragma: no cover — upsert 后必然存在
            raise RuntimeError(f"session_target upsert failed for {session_id}")
        return target

    def get(self, session_id: str) -> Optional[SessionTarget]:
        conn = self.db.get_connection()
        cursor = conn.execute(
            "SELECT * FROM session_target WHERE session_id = ?", (session_id,)
        )
        row = cursor.fetchone()
        return self._row_to_target(row) if row else None

    def get_by_goal(self, goal_id: str) -> Optional[SessionTarget]:
        conn = self.db.get_connection()
        cursor = conn.execute(
            "SELECT * FROM session_target WHERE goal_id = ? "
            "ORDER BY updated_at DESC LIMIT 1",
            (goal_id,),
        )
        row = cursor.fetchone()
        return self._row_to_target(row) if row else None

    def set_phase(self, session_id: str, phase: str) -> bool:
        conn = self.db.get_connection()
        cursor = conn.execute(
            "UPDATE session_target SET phase = ?, updated_at = ? WHERE session_id = ?",
            (phase, utc_now().isoformat(), session_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def set_blocked_count(self, session_id: str, count: int) -> bool:
        conn = self.db.get_connection()
        cursor = conn.execute(
            "UPDATE session_target SET consecutive_blocked = ?, updated_at = ? "
            "WHERE session_id = ?",
            (max(0, int(count)), utc_now().isoformat(), session_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def touch_continued(self, session_id: str) -> bool:
        """记录本轮续跑完成时间（不改变 phase）。"""
        now = utc_now().isoformat()
        conn = self.db.get_connection()
        cursor = conn.execute(
            "UPDATE session_target SET last_continued_at = ?, updated_at = ? "
            "WHERE session_id = ?",
            (now, now, session_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    # ─── 会话级单飞认领 ────────────────────────────────────────────

    def try_claim(self, session_id: str, lease_seconds: int = 120) -> bool:
        """CAS 认领（claim_running 0→1）。成功 True；已被占用/不存在 False。"""
        now = utc_now()
        expires = now + timedelta(seconds=lease_seconds)
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE session_target
            SET claim_running = 1, claimed_at = ?, lease_expires_at = ?
            WHERE session_id = ? AND claim_running = 0
            """,
            (now.isoformat(), expires.isoformat(), session_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def heartbeat_lease(self, session_id: str, lease_seconds: int = 120) -> None:
        expires = utc_now() + timedelta(seconds=lease_seconds)
        conn = self.db.get_connection()
        conn.execute(
            "UPDATE session_target SET lease_expires_at = ? "
            "WHERE session_id = ? AND claim_running = 1",
            (expires.isoformat(), session_id),
        )
        conn.commit()

    def release_claim(self, session_id: str) -> None:
        conn = self.db.get_connection()
        conn.execute(
            """
            UPDATE session_target
            SET claim_running = 0, claimed_at = NULL, lease_expires_at = NULL
            WHERE session_id = ?
            """,
            (session_id,),
        )
        conn.commit()

    # ─── 列表 / 删除 ────────────────────────────────────────────────

    def list_active(self) -> List[SessionTarget]:
        conn = self.db.get_connection()
        cursor = conn.execute(
            "SELECT * FROM session_target WHERE phase = ? ORDER BY updated_at DESC",
            (PHASE_ACTIVE,),
        )
        return [self._row_to_target(row) for row in cursor.fetchall()]

    def delete(self, session_id: str) -> bool:
        conn = self.db.get_connection()
        cursor = conn.execute(
            "DELETE FROM session_target WHERE session_id = ?", (session_id,)
        )
        conn.commit()
        return cursor.rowcount > 0

    def _row_to_target(self, row: sqlite3.Row) -> SessionTarget:
        return SessionTarget(
            session_id=row["session_id"],
            goal_id=row["goal_id"],
            phase=row["phase"],
            consecutive_blocked=row["consecutive_blocked"],
            last_continued_at=(
                ensure_utc(datetime.fromisoformat(row["last_continued_at"]))
                if row["last_continued_at"]
                else None
            ),
            created_at=(
                ensure_utc(datetime.fromisoformat(row["created_at"]))
                if row["created_at"]
                else None
            ),
            updated_at=(
                ensure_utc(datetime.fromisoformat(row["updated_at"]))
                if row["updated_at"]
                else None
            ),
        )
