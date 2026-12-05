"""选题构思会话的 SQLite 仓储（沿用 research_project/store.py 的加锁事务模式）。"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
<<<<<<< HEAD
from typing import Optional, Tuple
=======
from typing import Optional
>>>>>>> origin/main

from backend.data.database import _SQLITE_LOCK, Database
from backend.research_ideation.models import (
    IdeationSession,
    IdeationTurn,
    RQBrief,
    SeedLiterature,
    UserIntent,
)


class IdeationSessionRepository:
    def __init__(self, db: Database):
        self.db = db

    def ensure_schema(self) -> None:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            caller_owns_transaction = conn.in_transaction
            conn.execute("""
                CREATE TABLE IF NOT EXISTS ideation_sessions (
                    id TEXT PRIMARY KEY,
                    workspace_id TEXT,
                    status TEXT NOT NULL,
                    initial_direction TEXT NOT NULL,
                    turns_json TEXT NOT NULL DEFAULT '[]',
                    brief_json TEXT,
                    max_turns INTEGER NOT NULL DEFAULT 10,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            if not caller_owns_transaction:
                conn.commit()

    @contextmanager
    def _transaction(self):
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            if conn.in_transaction:
                raise RuntimeError(
                    "ideation repository requires an idle database connection"
                )
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def create(self, session: IdeationSession) -> None:
        turns_json = self._serialize_turns(session.turns)
        with self._transaction() as conn:
            conn.execute(
                """INSERT INTO ideation_sessions
                   (id, workspace_id, status, initial_direction,
                    turns_json, brief_json, max_turns, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(session.id),
                    session.workspace_id,
                    session.status.value,
                    session.initial_direction,
                    turns_json,
                    None,
                    session.max_turns,
                    session.created_at.isoformat(),
                    session.updated_at.isoformat(),
                ),
            )

    def get(self, session_id: uuid.UUID) -> Optional[IdeationSession]:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM ideation_sessions WHERE id = ?", (str(session_id),)
        ).fetchone()
        if row is None:
            return None
        return self._row_to_session(row)

    def update(self, session: IdeationSession) -> None:
        turns_json = self._serialize_turns(session.turns)
        brief_json = self._serialize_brief(session.brief) if session.brief else None
        with self._transaction() as conn:
            cursor = conn.execute(
                """UPDATE ideation_sessions
                   SET status = ?, turns_json = ?, brief_json = ?, updated_at = ?
                   WHERE id = ?""",
                (
                    session.status.value,
                    turns_json,
                    brief_json,
                    datetime.now(timezone.utc).isoformat(),  # noqa: UP017 — datetime.UTC 仅 Py3.11+
                    str(session.id),
                ),
            )
            if cursor.rowcount == 0:
                raise ValueError(f"Ideation session {session.id} not found")

    @staticmethod
<<<<<<< HEAD
    def _serialize_turns(turns: Tuple[IdeationTurn, ...]) -> str:
=======
    def _serialize_turns(turns: tuple[IdeationTurn, ...]) -> str:
>>>>>>> origin/main
        return json.dumps(
            [
                {
                    "role": t.role,
                    "content": t.content,
                    "turn_number": t.turn_number,
                    "detected_intent": t.detected_intent,
                }
                for t in turns
            ]
        )

    @staticmethod
    def _serialize_brief(brief: Optional[RQBrief]) -> Optional[str]:
        if brief is None:
            return None
        return json.dumps(
            {
                "research_question": brief.research_question,
                "hypotheses": list(brief.hypotheses),
                "key_concepts": list(brief.key_concepts),
                "method_hints": list(brief.method_hints),
                "seed_literature": [
                    {
                        "title": s.title,
                        "authors": list(s.authors),
                        "year": s.year,
                        "url": s.url,
                        "relevance_note": s.relevance_note,
                    }
                    for s in brief.seed_literature
                ],
                "user_intent": brief.user_intent,
            }
        )

    @staticmethod
    def _row_to_session(row) -> IdeationSession:
        turns_data = json.loads(row["turns_json"])
        turns = tuple(
            IdeationTurn(
                role=t["role"],
                content=t["content"],
                turn_number=t["turn_number"],
                detected_intent=t.get("detected_intent"),
            )
            for t in turns_data
        )
        brief_data = json.loads(row["brief_json"]) if row["brief_json"] else None
        brief = _brief_from_dict(brief_data) if brief_data else None
        return IdeationSession(
            id=uuid.UUID(row["id"]),
            workspace_id=row["workspace_id"],
            status=UserIntent(row["status"]),
            initial_direction=row["initial_direction"],
            turns=turns,
            brief=brief,
            max_turns=row["max_turns"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )


def _brief_from_dict(data: dict) -> RQBrief:
    seeds = tuple(
        SeedLiterature(
            title=s["title"],
            authors=tuple(s.get("authors", ())),
            year=s.get("year"),
            url=s.get("url"),
            relevance_note=s.get("relevance_note", ""),
        )
        for s in data.get("seed_literature", ())
    )
    return RQBrief(
        research_question=data["research_question"],
        hypotheses=tuple(data.get("hypotheses", ())),
        key_concepts=tuple(data.get("key_concepts", ())),
        method_hints=tuple(data.get("method_hints", ())),
        seed_literature=seeds,
        user_intent=data.get("user_intent", "exploratory"),
    )
