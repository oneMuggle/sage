"""研究方向项目的 SQLite 仓储（沿用 CatalogRepository 的加锁事务模式）。"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
<<<<<<< HEAD
from typing import List, Optional
=======
from typing import Optional
>>>>>>> origin/main

from backend.data.database import _SQLITE_LOCK, Database
from backend.research_project.models import (
    OutputType,
    PhaseRecord,
    PhaseStatus,
    ResearchPhase,
    ResearchProject,
)


class ResearchProjectRepository:
    def __init__(self, db: Database):
        self.db = db

    def ensure_schema(self) -> None:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            # 若调用方已开启事务，DDL 归其所有，绝不在此处提前提交。
            caller_owns_transaction = conn.in_transaction
            conn.execute("""
                CREATE TABLE IF NOT EXISTS research_projects (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    output_type TEXT NOT NULL,
                    current_phase TEXT NOT NULL,
                    workspace_id TEXT,
                    knowledge_scope TEXT,
                    phases_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS research_writing_links (
                    project_id TEXT NOT NULL,
                    writing_session_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, writing_session_id)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS research_project_passports (
                    project_id TEXT PRIMARY KEY,
                    passport_dir TEXT NOT NULL,
                    run_id TEXT,
                    manifest_sha256 TEXT,
                    bound_at TEXT NOT NULL
                )
            """)
            if not caller_owns_transaction:
                conn.commit()

    @contextmanager
    def _transaction(self):
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            # 绝不在另一仓库/调用方拥有的事务里再开事务（与 CatalogRepository 一致）。
            if conn.in_transaction:
                raise RuntimeError(
                    "research_project repository requires an idle database connection"
                )
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def create(self, project: ResearchProject) -> None:
        phases_json = self._serialize_phases(project.phases)
        with self._transaction() as conn:
            conn.execute(
                """INSERT INTO research_projects
                   (id, title, output_type, current_phase, workspace_id,
                    knowledge_scope, phases_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(project.id),
                    project.title,
                    project.output_type.value,
                    project.current_phase.value,
                    project.workspace_id,
                    project.knowledge_scope,
                    phases_json,
                    project.created_at.isoformat(),
                    project.updated_at.isoformat(),
                ),
            )

<<<<<<< HEAD
    def get(self, project_id: uuid.UUID) -> Optional[ResearchProject]:
=======
    def get(self, project_id: uuid.UUID) -> ResearchProject | None:
>>>>>>> origin/main
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM research_projects WHERE id = ?", (str(project_id),)
        ).fetchone()
        if row is None:
            return None
        return self._row_to_project(row)

<<<<<<< HEAD
    def list_projects(self, limit: int = 50) -> List[ResearchProject]:
=======
    def list_projects(self, limit: int = 50) -> list[ResearchProject]:
>>>>>>> origin/main
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT * FROM research_projects ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._row_to_project(r) for r in rows]

    def update_phase(self, project_id: uuid.UUID, record: PhaseRecord) -> None:
        # 读改写整体在 BEGIN IMMEDIATE + _SQLITE_LOCK 内完成（与 CatalogRepository
        # 纪律一致），否则并发写会基于同一快照重写整份 phases_json 而丢更新。
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM research_projects WHERE id = ?", (str(project_id),)
            ).fetchone()
            if row is None:
                raise ValueError(f"Project {project_id} not found")
            project = self._row_to_project(row)
            new_phases = [p for p in project.phases if p.phase != record.phase]
            new_phases.append(record)
            phases_json = self._serialize_phases(new_phases)
            now = datetime.now(timezone.utc).isoformat()  # noqa: UP017 — datetime.UTC 仅 Py3.11+
            conn.execute(
                """UPDATE research_projects
                   SET phases_json = ?, updated_at = ?
                   WHERE id = ?""",
                (phases_json, now, str(project_id)),
            )

    def advance_phase(self, project_id: uuid.UUID, new_phase: ResearchPhase) -> None:
        now = datetime.now(timezone.utc).isoformat()  # noqa: UP017 — datetime.UTC 仅 Py3.11+
        with self._transaction() as conn:
            cursor = conn.execute(
                """UPDATE research_projects
                   SET current_phase = ?, updated_at = ?
                   WHERE id = ?""",
                (new_phase.value, now, str(project_id)),
            )
            if cursor.rowcount == 0:
                raise ValueError(f"Project {project_id} not found")

    def bind_writing_session(
        self, project_id: uuid.UUID, writing_session_id: str
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()  # noqa: UP017 — datetime.UTC 仅 Py3.11+
        with self._transaction() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO research_writing_links
                   (project_id, writing_session_id, created_at)
                   VALUES (?, ?, ?)""",
                (str(project_id), writing_session_id, now),
            )

    def get_bound_writing_session(self, project_id: uuid.UUID) -> Optional[str]:
        conn = self.db.get_connection()
        row = conn.execute(
            """SELECT writing_session_id FROM research_writing_links
               WHERE project_id = ?
               ORDER BY created_at DESC LIMIT 1""",
            (str(project_id),),
        ).fetchone()
        if row is None:
            return None
        return row["writing_session_id"]

    def bind_passport(
        self,
        project_id: uuid.UUID,
        passport_dir: str,
        run_id: Optional[str] = None,
        manifest_sha256: Optional[str] = None,
    ) -> None:
        """显式绑定项目 ↔ 材料护照目录（一个项目一个绑定，后者覆盖前者）。"""
        now = datetime.now(timezone.utc).isoformat()  # noqa: UP017
        with self._transaction() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO research_project_passports
                   (project_id, passport_dir, run_id, manifest_sha256, bound_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (str(project_id), passport_dir, run_id, manifest_sha256, now),
            )

    def get_bound_passport(self, project_id: uuid.UUID) -> Optional[dict]:
        """返回项目绑定的护照信息；未绑定返回 None。"""
        conn = self.db.get_connection()
        row = conn.execute(
            """SELECT * FROM research_project_passports WHERE project_id = ?""",
            (str(project_id),),
        ).fetchone()
        if row is None:
            return None
        return {
            "passport_dir": row["passport_dir"],
            "run_id": row["run_id"],
            "manifest_sha256": row["manifest_sha256"],
            "bound_at": row["bound_at"],
        }

    @staticmethod
    def _serialize_phases(phases) -> str:
        return json.dumps(
            [
                {
                    "phase": p.phase.value,
                    "status": p.status.value,
                    "entered_at": p.entered_at.isoformat() if p.entered_at else None,
                    "completed_at": p.completed_at.isoformat() if p.completed_at else None,
                    "artifacts": list(p.artifacts),
                }
                for p in phases
            ]
        )

    @staticmethod
    def _row_to_project(row) -> ResearchProject:
        phases_data = json.loads(row["phases_json"])
        phases = tuple(
            PhaseRecord(
                phase=ResearchPhase(p["phase"]),
                status=PhaseStatus(p["status"]),
                entered_at=datetime.fromisoformat(p["entered_at"]) if p["entered_at"] else None,
                completed_at=datetime.fromisoformat(p["completed_at"])
                if p["completed_at"]
                else None,
                artifacts=tuple(p.get("artifacts", [])),
            )
            for p in phases_data
        )
        return ResearchProject(
            id=uuid.UUID(row["id"]),
            title=row["title"],
            output_type=OutputType(row["output_type"]),
            current_phase=ResearchPhase(row["current_phase"]),
            workspace_id=row["workspace_id"],
            phases=phases,
            knowledge_scope=row["knowledge_scope"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )
