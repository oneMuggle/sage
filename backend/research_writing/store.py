"""写作会话的 SQLite 仓储（照抄 ``research_ideation/store.py`` 的加锁事务纪律）。

两张表而非一个大 JSON 字段：分节内容会被反复读写（生成 / 编辑 / 核验 3–5 次），
两张表让「改一节」只 UPDATE 一行，避免整份 outline 反复重写带来的写放大。
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from backend.data.database import _SQLITE_LOCK, Database
from backend.research_writing.models import (
    SectionState,
    SectionStatus,
    WritingOutline,
    WritingSession,
    WritingSessionStatus,
    outline_from_dict,
)


def _serialize_outline(outline: Optional[WritingOutline]) -> Optional[str]:
    if outline is None:
        return None
    return json.dumps(outline.to_dict())


def _serialize_verification(verification: Optional[Dict[str, Any]]) -> Optional[str]:
    if verification is None:
        return None
    return json.dumps(verification)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()  # noqa: UP017


class WritingSessionRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def ensure_schema(self) -> None:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            caller_owns_transaction = conn.in_transaction
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS writing_sessions (
                    id TEXT PRIMARY KEY,
                    workspace_id TEXT,
                    workspace_path TEXT NOT NULL,
                    ideation_session_id TEXT,
                    passport_dir TEXT,
                    template_id TEXT,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL,
                    outline_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS writing_sections (
                    session_id TEXT NOT NULL,
                    section_id TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    word_count INTEGER NOT NULL DEFAULT 0,
                    verification_json TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (session_id, section_id)
                )
                """
            )
            if not caller_owns_transaction:
                conn.commit()

    @contextmanager
    def _transaction(self):
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            if conn.in_transaction:
                raise RuntimeError(
                    "writing repository requires an idle database connection"
                )
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def create(self, session: WritingSession) -> None:
        """写入会话与分节初始状态（outline 的每个节 → PENDING 行）。"""
        with self._transaction() as conn:
            conn.execute(
                """INSERT INTO writing_sessions
                   (id, workspace_id, workspace_path, ideation_session_id,
                    passport_dir, template_id, title, status, outline_json,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(session.id),
                    session.workspace_id,
                    session.workspace_path,
                    session.ideation_session_id,
                    session.passport_dir,
                    session.template_id,
                    session.title,
                    session.status.value,
                    _serialize_outline(session.outline),
                    session.created_at.isoformat(),
                    session.updated_at.isoformat(),
                ),
            )
            if session.outline is not None:
                for plan in session.outline.sections:
                    state = SectionState(
                        section_id=plan.id,
                        position=plan.order,
                        status=SectionStatus.PENDING,
                        updated_at=session.created_at,
                    )
                    self._write_section_locked(conn, session.id, state)

    def get(self, session_id: uuid.UUID) -> Optional[WritingSession]:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM writing_sessions WHERE id = ?", (str(session_id),)
        ).fetchone()
        if row is None:
            return None
        return self._row_to_session(row)

    def update_session(self, session: WritingSession) -> None:
        with self._transaction() as conn:
            cursor = conn.execute(
                """UPDATE writing_sessions
                   SET title = ?, status = ?, outline_json = ?,
                       workspace_id = ?, workspace_path = ?,
                       ideation_session_id = ?, passport_dir = ?,
                       template_id = ?, updated_at = ?
                   WHERE id = ?""",
                (
                    session.title,
                    session.status.value,
                    _serialize_outline(session.outline),
                    session.workspace_id,
                    session.workspace_path,
                    session.ideation_session_id,
                    session.passport_dir,
                    session.template_id,
                    _now_iso(),
                    str(session.id),
                ),
            )
            if cursor.rowcount == 0:
                raise ValueError(f"writing session {session.id} not found")

    def update_section(
        self,
        session_id: uuid.UUID,
        state: SectionState,
    ) -> None:
        with self._transaction() as conn:
            cursor = conn.execute(
                """UPDATE writing_sections
                   SET position = ?, status = ?, content = ?, word_count = ?,
                       verification_json = ?, updated_at = ?
                   WHERE session_id = ? AND section_id = ?""",
                (
                    state.position,
                    state.status.value,
                    state.content,
                    state.word_count,
                    _serialize_verification(state.verification),
                    state.updated_at.isoformat()
                    if state.updated_at
                    else _now_iso(),
                    str(session_id),
                    state.section_id,
                ),
            )
            if cursor.rowcount == 0:
                raise ValueError(
                    f"section {state.section_id} of session {session_id} not found"
                )

    def get_section(
        self,
        session_id: uuid.UUID,
        section_id: str,
    ) -> Optional[SectionState]:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM writing_sections WHERE session_id = ? AND section_id = ?",
            (str(session_id), section_id),
        ).fetchone()
        if row is None:
            return None
        return self._row_to_section(row)

    def list_sections(self, session_id: uuid.UUID) -> Tuple[SectionState, ...]:
        return self._load_sections(session_id)

    def _load_sections(self, session_id: uuid.UUID) -> Tuple[SectionState, ...]:
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT * FROM writing_sections WHERE session_id = ?",
            (str(session_id),),
        ).fetchall()
        return tuple(self._row_to_section(row) for row in rows)

    @staticmethod
    def _write_section_locked(conn, session_id: uuid.UUID, state: SectionState) -> None:
        conn.execute(
            """INSERT OR REPLACE INTO writing_sections
               (session_id, section_id, position, status, content, word_count,
                verification_json, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                str(session_id),
                state.section_id,
                state.position,
                state.status.value,
                state.content,
                state.word_count,
                _serialize_verification(state.verification),
                state.updated_at.isoformat() if state.updated_at else _now_iso(),
            ),
        )

    @staticmethod
    def _row_to_section(row) -> SectionState:
        verification = (
            json.loads(row["verification_json"])
            if row["verification_json"]
            else None
        )
        return SectionState(
            section_id=row["section_id"],
            position=row["position"],
            status=SectionStatus(row["status"]),
            content=row["content"],
            word_count=row["word_count"],
            verification=verification,
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def _row_to_session(self, row) -> WritingSession:
        outline = (
            outline_from_dict(json.loads(row["outline_json"]))
            if row["outline_json"]
            else None
        )
        sections = self._load_sections(uuid.UUID(row["id"]))
        return WritingSession(
            id=uuid.UUID(row["id"]),
            workspace_id=row["workspace_id"],
            workspace_path=row["workspace_path"],
            ideation_session_id=row["ideation_session_id"],
            passport_dir=row["passport_dir"],
            template_id=row["template_id"],
            title=row["title"],
            status=WritingSessionStatus(row["status"]),
            outline=outline,
            sections=tuple(sorted(sections, key=lambda state: state.position)),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )
