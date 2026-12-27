"""写作会话的 SQLite 仓储（照抄 ``research_ideation/store.py`` 的加锁事务纪律）。

两张表而非一个大 JSON 字段：分节内容会被反复读写（生成 / 编辑 / 核验 3–5 次），
两张表让「改一节」只 UPDATE 一行，避免整份 outline 反复重写带来的写放大。
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from backend.data.database import _SQLITE_LOCK, Database
from backend.research_writing.bilingual_abstract import (
    normalize_bilingual_abstract,
)
from backend.research_writing.models import (
    SectionState,
    SectionStatus,
    WritingOutline,
    WritingSession,
    WritingSessionStatus,
    outline_from_dict,
)
from backend.research_writing.style_profile import StyleProfile


def _serialize_outline(outline: Optional[WritingOutline]) -> Optional[str]:
    if outline is None:
        return None
    return json.dumps(outline.to_dict())


def _serialize_verification(verification: Optional[Dict[str, Any]]) -> Optional[str]:
    if verification is None:
        return None
    return json.dumps(verification)


def _serialize_json_field(payload: Optional[Dict[str, Any]]) -> Optional[str]:
    if payload is None:
        return None
    return json.dumps(payload, ensure_ascii=False)


def _parse_optional_json(raw: Optional[str]) -> Optional[Dict[str, Any]]:
    """解析可空 JSON 列；损坏 / 非对象一律按 None（读侧 fail-open）。"""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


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
            # P2-5：草稿多版本留痕（时间戳版本，update_session 变更时自动快照）。
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS writing_draft_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    draft TEXT NOT NULL,
                    char_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    UNIQUE(session_id, version)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_writing_draft_versions_session "
                "ON writing_draft_versions(session_id, version DESC)"
            )
            columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(writing_sessions)")
            }
            if "draft" not in columns:
                # 旧库安全迁移：P0-4 新增汇编草稿列。
                conn.execute(
                    "ALTER TABLE writing_sessions ADD COLUMN draft TEXT NOT NULL DEFAULT ''"
                )
            if "style_profile_json" not in columns:
                # P1-6：风格校准画像列。
                conn.execute(
                    "ALTER TABLE writing_sessions ADD COLUMN style_profile_json TEXT"
                )
            if "bilingual_abstract_json" not in columns:
                # P1-6：双语摘要列。
                conn.execute(
                    "ALTER TABLE writing_sessions ADD COLUMN bilingual_abstract_json TEXT"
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

    def list_sessions_by_workspace(
        self, workspace_path: str, limit: int = 50
    ) -> List[WritingSession]:
        """列出某工作区的写作会话（按 updated_at 倒序）。"""
        conn = self.db.get_connection()
        rows = conn.execute(
            """SELECT * FROM writing_sessions
               WHERE workspace_path = ?
               ORDER BY updated_at DESC LIMIT ?""",
            (workspace_path, limit),
        ).fetchall()
        return [self._row_to_session(row) for row in rows]

    def list_sessions_by_workspace_id(
        self, workspace_id: str, limit: int = 50
    ) -> List[WritingSession]:
        """列出绑定某项目（workspace_id = 流水线 project_id）的写作会话。

        供入口建议（entry-suggestion）探测「是否已有稿件」等素材；
        按 updated_at 倒序。
        """
        conn = self.db.get_connection()
        rows = conn.execute(
            """SELECT * FROM writing_sessions
               WHERE workspace_id = ?
               ORDER BY updated_at DESC LIMIT ?""",
            (workspace_id, limit),
        ).fetchall()
        return [self._row_to_session(row) for row in rows]

    def update_session(self, session: WritingSession) -> None:
        with self._transaction() as conn:
            prior = conn.execute(
                "SELECT draft FROM writing_sessions WHERE id = ?",
                (str(session.id),),
            ).fetchone()
            cursor = conn.execute(
                """UPDATE writing_sessions
                   SET title = ?, status = ?, outline_json = ?,
                       workspace_id = ?, workspace_path = ?,
                       ideation_session_id = ?, passport_dir = ?,
                       template_id = ?, draft = ?, style_profile_json = ?,
                       bilingual_abstract_json = ?, updated_at = ?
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
                    session.draft,
                    _serialize_json_field(session.style_profile),
                    _serialize_json_field(session.bilingual_abstract),
                    _now_iso(),
                    str(session.id),
                ),
            )
            if cursor.rowcount == 0:
                raise ValueError(f"writing session {session.id} not found")
            old_draft = (prior["draft"] if prior is not None else "") or ""
            new_draft = session.draft or ""
            # P2-5：草稿内容变化（且非空）→ 自动落一个时间戳版本快照。
            if new_draft.strip() and new_draft != old_draft:
                self._snapshot_draft_locked(conn, session.id, new_draft)

    def _snapshot_draft_locked(
        self, conn, session_id: uuid.UUID, draft: str
    ) -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) AS v FROM writing_draft_versions "
            "WHERE session_id = ?",
            (str(session_id),),
        ).fetchone()
        version = int(row["v"]) + 1
        conn.execute(
            """INSERT INTO writing_draft_versions
               (session_id, version, draft, char_count, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (str(session_id), version, draft, len(draft), _now_iso()),
        )
        return version

    def list_draft_versions(
        self, session_id: uuid.UUID
    ) -> List[Dict[str, Any]]:
        """草稿版本列表（不含正文，version 倒序）。"""
        conn = self.db.get_connection()
        rows = conn.execute(
            """SELECT version, char_count, created_at FROM writing_draft_versions
               WHERE session_id = ? ORDER BY version DESC""",
            (str(session_id),),
        ).fetchall()
        return [
            {
                "version": int(row["version"]),
                "char_count": int(row["char_count"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def get_draft_version(
        self, session_id: uuid.UUID, version: int
    ) -> Optional[Dict[str, Any]]:
        """取某版本草稿全文；不存在返回 None。"""
        conn = self.db.get_connection()
        row = conn.execute(
            """SELECT version, draft, char_count, created_at
               FROM writing_draft_versions
               WHERE session_id = ? AND version = ?""",
            (str(session_id), int(version)),
        ).fetchone()
        if row is None:
            return None
        return {
            "version": int(row["version"]),
            "draft": row["draft"],
            "char_count": int(row["char_count"]),
            "created_at": row["created_at"],
        }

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

    def upsert_section(self, session_id: uuid.UUID, state: SectionState) -> None:
        """写入/覆盖单节运行态（生成、编辑、确认共用）。"""
        with self._transaction() as conn:
            self._write_section_locked(conn, session_id, state)

    def ensure_section_rows(self, session_id: uuid.UUID, plans) -> None:
        """按大纲物化章节行（PENDING）；已存在的行不覆盖，保留写作进度。"""
        with self._transaction() as conn:
            for plan in plans:
                conn.execute(
                    """INSERT OR IGNORE INTO writing_sections
                       (session_id, section_id, position, status, content,
                        word_count, verification_json, updated_at)
                       VALUES (?, ?, ?, ?, '', 0, NULL, ?)""",
                    (
                        str(session_id),
                        plan.id,
                        plan.order,
                        SectionStatus.PENDING.value,
                        _now_iso(),
                    ),
                )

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
        keys = row.keys()
        raw_profile = _parse_optional_json(
            row["style_profile_json"] if "style_profile_json" in keys else None
        )
        profile = (
            StyleProfile.from_dict(raw_profile)
            if raw_profile is not None
            else None
        )
        raw_abstract = _parse_optional_json(
            row["bilingual_abstract_json"]
            if "bilingual_abstract_json" in keys
            else None
        )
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
            draft=row["draft"] if "draft" in keys else "",
            style_profile=profile.to_dict() if profile is not None else None,
            bilingual_abstract=normalize_bilingual_abstract(raw_abstract),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )
