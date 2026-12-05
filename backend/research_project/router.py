"""研究项目 REST API 路由（CRUD + 阶段推进 + 护照绑定）。"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.literature.passport import verify_passport
from backend.research_project.links import (
    resolve_passport_dir,
    resolve_run_passport_dir,
)
from backend.research_project.models import (
    OutputType,
    ResearchPhase,
    ResearchProject,
)
from backend.research_project.state_machine import (
    InvalidPhaseTransition,
    build_next_phase_record,
    validate_transition,
)
from backend.research_project.store import ResearchProjectRepository


class CreateProjectRequest(BaseModel):
    title: str
    output_type: str = "paper"
    workspace_id: Optional[str] = None


class AdvancePhaseRequest(BaseModel):
    target_phase: str


class BindWritingSessionRequest(BaseModel):
    workspace_path: str


class BindPassportRequest(BaseModel):
    workspace_path: str
    run_id: str


def create_research_router(
    repo_provider: Callable[[], ResearchProjectRepository],
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/research-projects", tags=["research-projects"])

    @router.post("", status_code=201)
    def create_project(body: CreateProjectRequest):
        repo = repo_provider()
        try:
            output_type = OutputType(body.output_type)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"无效的成果类型: {body.output_type}"
            ) from exc
        project_id = uuid.uuid4()
        project = ResearchProject(
            id=project_id,
            title=body.title,
            output_type=output_type,
            current_phase=ResearchPhase.TOPIC_SELECTION,
            workspace_id=body.workspace_id,
            phases=(),
        )
        repo.create(project)
        loaded = repo.get(project_id)
        return _project_to_dict(loaded)

    @router.get("")
    def list_projects(limit: int = 50):
        repo = repo_provider()
        projects = repo.list_projects(limit=limit)
        return [_project_to_dict(p) for p in projects]

    @router.get("/{project_id}")
    def get_project(project_id: uuid.UUID):
        repo = repo_provider()
        project = repo.get(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="研究项目不存在")
        return _project_to_dict(project)

    @router.post("/{project_id}/advance-phase")
    def advance_phase(project_id: uuid.UUID, body: AdvancePhaseRequest):
        repo = repo_provider()
        project = repo.get(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="研究项目不存在")
        try:
            target = ResearchPhase(body.target_phase)
            validate_transition(project.current_phase, target)
        except (ValueError, InvalidPhaseTransition) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        completed_record = build_next_phase_record(
            project.current_phase,
            completed=True,
            completed_at=datetime.now(timezone.utc),  # noqa: UP017 — datetime.UTC 仅 Py3.11+
        )
        repo.update_phase(project_id, completed_record)
        repo.advance_phase(project_id, target)
        next_record = build_next_phase_record(target)
        repo.update_phase(project_id, next_record)
        updated = repo.get(project_id)
        return _project_to_dict(updated)

    @router.post("/{project_id}/passport")
    def bind_passport_endpoint(
        project_id: uuid.UUID, body: BindPassportRequest
    ):
        """显式绑定项目 ↔ literature run 的材料护照（替代 mtime 猜测）。"""
        repo = repo_provider()
        project = repo.get(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="研究项目不存在")
        passport_dir = resolve_run_passport_dir(body.workspace_path, body.run_id)
        if passport_dir is None:
            raise HTTPException(
                status_code=400,
                detail="未找到该 run 的护照（请先在文献阶段生成护照并导出）",
            )
        verdict = verify_passport(Path(passport_dir))
        if not verdict.get("ok"):
            reason = str(verdict.get("reason") or "").strip()
            raise HTTPException(
                status_code=422,
                detail=f"护照校验失败: {reason or '哈希不匹配或文件缺失'}",
            )
        manifest_path = Path(passport_dir) / "manifest.json"
        digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        repo.bind_passport(project_id, passport_dir, body.run_id, digest)
        return {
            "project_id": str(project_id),
            "passport_dir": passport_dir,
            "run_id": body.run_id,
            "manifest_sha256": digest,
        }

    @router.get("/{project_id}/passport")
    def get_passport_endpoint(project_id: uuid.UUID):
        repo = repo_provider()
        project = repo.get(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="研究项目不存在")
        bound = repo.get_bound_passport(project_id)
        return {
            "project_id": str(project_id),
            "passport_dir": bound["passport_dir"] if bound else None,
            "run_id": bound["run_id"] if bound else None,
            "manifest_sha256": bound["manifest_sha256"] if bound else None,
            "bound_at": bound["bound_at"] if bound else None,
        }

    @router.post("/{project_id}/writing-session", status_code=201)
    def bind_writing_session_endpoint(
        project_id: uuid.UUID, body: BindWritingSessionRequest
    ):
        repo = repo_provider()
        project = repo.get(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="研究项目不存在")
        bound = repo.get_bound_passport(project_id)
        if bound is not None:
            passport_dir = bound["passport_dir"]
            passport_source = "bound"
        else:
            passport_dir = resolve_passport_dir(project, body.workspace_path)
            if passport_dir is None:
                raise HTTPException(
                    status_code=400,
                    detail="在 workspace 下未找到含 manifest.json 的护照目录",
                )
            # legacy 回退：把 mtime 猜测结果落库，避免下次再猜。
            repo.bind_passport(project_id, passport_dir, None, None)
            passport_source = "mtime_fallback"
        session_id = uuid.uuid4()
        repo.bind_writing_session(project_id, str(session_id))
        return {
            "project_id": str(project_id),
            "writing_session_id": str(session_id),
            "passport_dir": passport_dir,
            "passport_source": passport_source,
        }

    @router.get("/{project_id}/writing-session")
    def get_writing_session(project_id: uuid.UUID):
        repo = repo_provider()
        project = repo.get(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="研究项目不存在")
        session_id = repo.get_bound_writing_session(project_id)
        return {
            "project_id": str(project_id),
            "writing_session_id": session_id,
        }

    return router


def _project_to_dict(project: ResearchProject) -> dict:
    return {
        "id": str(project.id),
        "title": project.title,
        "output_type": project.output_type.value,
        "current_phase": project.current_phase.value,
        "workspace_id": project.workspace_id,
        "phases": [
            {
                "phase": p.phase.value,
                "status": p.status.value,
                "entered_at": p.entered_at.isoformat() if p.entered_at else None,
                "completed_at": p.completed_at.isoformat() if p.completed_at else None,
                "artifacts": list(p.artifacts),
            }
            for p in project.phases
        ],
        "created_at": project.created_at.isoformat(),
        "updated_at": project.updated_at.isoformat(),
    }
