# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""目标立项提案仓储（v56 ``goal_proposals`` 表）。

对话侧 ``goal_draft`` 工具生成的立项提案落在本表：
``payload`` 为提案 JSON（契约/检查点/门禁/预算/时窗/验收模式等），
``status`` ∈ ``pending`` / ``confirmed`` / ``dismissed``；确认后
``created_goal_id`` 指向落库目标（幂等：同一提案重复确认直接返回已建目标）。
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from backend.data.database import get_database
from backend.utils.timezones import utc_now

logger = logging.getLogger(__name__)

PROPOSAL_STATUS_PENDING = "pending"
PROPOSAL_STATUS_CONFIRMED = "confirmed"
PROPOSAL_STATUS_DISMISSED = "dismissed"


class GoalProposalRepository:
    """SQLite-backed goal_proposals CRUD"""

    def __init__(self) -> None:
        self.db = get_database()

    def create(
        self,
        proposal_id: str,
        session_id: Optional[str],
        payload: Dict[str, Any],
    ) -> Dict[str, Any]:
        now = utc_now().isoformat()
        conn = self.db.get_connection()
        conn.execute(
            """
            INSERT INTO goal_proposals (
                id, session_id, payload, status, created_goal_id,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                proposal_id,
                session_id,
                json.dumps(payload, ensure_ascii=False),
                PROPOSAL_STATUS_PENDING,
                None,
                now,
                now,
            ),
        )
        conn.commit()
        return self.get(proposal_id) or {
            "id": proposal_id,
            "session_id": session_id,
            "payload": payload,
            "status": PROPOSAL_STATUS_PENDING,
            "created_goal_id": None,
            "created_at": now,
            "updated_at": now,
        }

    def get(self, proposal_id: str) -> Optional[Dict[str, Any]]:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM goal_proposals WHERE id = ?", (proposal_id,)
        ).fetchone()
        return self._row_to_dict(row) if row is not None else None

    def list_pending(
        self, session_id: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        conn = self.db.get_connection()
        if session_id:
            rows = conn.execute(
                "SELECT * FROM goal_proposals "
                "WHERE status = 'pending' AND session_id = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (session_id, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM goal_proposals WHERE status = 'pending' "
                "ORDER BY created_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def mark_confirmed(self, proposal_id: str, goal_id: str) -> bool:
        """pending → confirmed（仅 pending 可确认；重复确认返回 False）。"""
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE goal_proposals
            SET status = 'confirmed', created_goal_id = ?, updated_at = ?
            WHERE id = ? AND status = 'pending'
            """,
            (goal_id, utc_now().isoformat(), proposal_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def mark_dismissed(self, proposal_id: str) -> bool:
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE goal_proposals
            SET status = 'dismissed', updated_at = ?
            WHERE id = ? AND status = 'pending'
            """,
            (utc_now().isoformat(), proposal_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    @staticmethod
    def _row_to_dict(row: Any) -> Dict[str, Any]:
        try:
            payload = json.loads(row["payload"]) if row["payload"] else {}
        except (TypeError, ValueError):
            payload = {}
        return {
            "id": row["id"],
            "session_id": row["session_id"],
            "payload": payload,
            "status": row["status"],
            "created_goal_id": row["created_goal_id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
