"""研究方向项目的 SQLite 仓储（沿用 CatalogRepository 的加锁事务模式）。"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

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
            conn.commit()

    @contextmanager
    def _transaction(self):
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def create(self, project: ResearchProject) -> None:
        phases_json = json.dumps(
            [
                {
                    "phase": p.phase.value,
                    "status": p.status.value,
                    "entered_at": p.entered_at.isoformat() if p.entered_at else None,
                    "completed_at": p.completed_at.isoformat() if p.completed_at else None,
                    "artifacts": list(p.artifacts),
                }
                for p in project.phases
            ]
        )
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

    def get(self, project_id: uuid.UUID) -> ResearchProject | None:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM research_projects WHERE id = ?", (str(project_id),)
        ).fetchone()
        if row is None:
            return None
        return self._row_to_project(row)

    def list_projects(self, limit: int = 50) -> list[ResearchProject]:
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT * FROM research_projects ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._row_to_project(r) for r in rows]

    def update_phase(self, project_id: uuid.UUID, record: PhaseRecord) -> None:
        project = self.get(project_id)
        if project is None:
            raise ValueError(f"Project {project_id} not found")
        new_phases = [p for p in project.phases if p.phase != record.phase]
        new_phases.append(record)
        phases_json = json.dumps(
            [
                {
                    "phase": p.phase.value,
                    "status": p.status.value,
                    "entered_at": p.entered_at.isoformat() if p.entered_at else None,
                    "completed_at": p.completed_at.isoformat() if p.completed_at else None,
                    "artifacts": list(p.artifacts),
                }
                for p in new_phases
            ]
        )
        now = datetime.now(timezone.utc).isoformat()  # noqa: UP017 — datetime.UTC 仅 Py3.11+
        with self._transaction() as conn:
            conn.execute(
                """UPDATE research_projects
                   SET phases_json = ?, updated_at = ?
                   WHERE id = ?""",
                (phases_json, now, str(project_id)),
            )

    def advance_phase(self, project_id: uuid.UUID, new_phase: ResearchPhase) -> None:
        now = datetime.now(timezone.utc).isoformat()  # noqa: UP017 — datetime.UTC 仅 Py3.11+
        with self._transaction() as conn:
            conn.execute(
                """UPDATE research_projects
                   SET current_phase = ?, updated_at = ?
                   WHERE id = ?""",
                (new_phase.value, now, str(project_id)),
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
