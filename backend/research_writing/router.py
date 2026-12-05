"""论文结构化写作 REST API 路由（PR A：模板 + 大纲）。

五个端点：
- GET  /templates                      列出可用写作模板
- POST /sessions                       创建写作会话（装载 brief + passport）
- GET  /sessions/{id}                  获取写作会话（含分节状态）
- POST /sessions/{id}/outline          生成 / 重生成大纲
- POST /sessions/{id}/outline/confirm  确认大纲，进入 writing 状态
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from typing import Callable, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.research_writing.inputs import (
    InputError,
    load_writing_inputs,
)
from backend.research_writing.models import (
    WritingOutline,
    WritingSession,
    WritingSessionStatus,
)
from backend.research_writing.outline import OutlineArchitect
from backend.research_writing.store import WritingSessionRepository
from backend.research_writing.templates import get_template, list_templates

log = logging.getLogger(__name__)


class SectionTemplateDTO(BaseModel):
    id: str
    title: str
    order: int
    guidance: str
    target_words: dict
    requires_citations: bool
    min_sources: int


class TemplateDTO(BaseModel):
    id: str
    name: str
    description: str
    sections: List[SectionTemplateDTO]


class SectionStateDTO(BaseModel):
    section_id: str
    position: int
    status: str
    content: str
    word_count: int
    verification: Optional[dict]
    updated_at: str


class WritingOutlineDTO(BaseModel):
    title: str
    sections: List[dict]
    rejected_keys: List[str]


class WritingSessionDTO(BaseModel):
    id: str
    workspace_id: Optional[str]
    ideation_session_id: Optional[str]
    passport_dir: Optional[str]
    template_id: Optional[str]
    title: str
    status: str
    outline: Optional[WritingOutlineDTO]
    sections: List[SectionStateDTO]
    created_at: str
    updated_at: str


class CreateSessionRequest(BaseModel):
    ideation_session_id: str
    passport_dir: str
    workspace_id: Optional[str] = None
    workspace_path: str
    template_id: Optional[str] = None


class GenerateOutlineRequest(BaseModel):
    template_id: Optional[str] = None


class ConfirmOutlineRequest(BaseModel):
    title: Optional[str] = None


def create_writing_router(
    writing_repo_factory: Callable[[], WritingSessionRepository],
    ideation_repo_factory: Callable[[], object],
    outline_agent_factory: Callable[[], OutlineArchitect],
) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/research-writing",
        tags=["research-writing"],
    )

    @router.get("/templates", response_model=List[TemplateDTO])
    def templates_endpoint():
        return [_template_to_dto(t) for t in list_templates()]

    @router.post("/sessions", response_model=WritingSessionDTO)
    async def create_session(body: CreateSessionRequest):
        ideation_repo = ideation_repo_factory()
        try:
            inputs = load_writing_inputs(
                ideation_session_id=body.ideation_session_id,
                passport_dir=body.passport_dir,
                workspace_path=body.workspace_path,
                repository=ideation_repo,
            )
        except InputError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        template_id = body.template_id
        if template_id:
            try:
                get_template(template_id)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        session = WritingSession(
            id=uuid.uuid4(),
            workspace_id=body.workspace_id,
            workspace_path=body.workspace_path,
            ideation_session_id=body.ideation_session_id,
            passport_dir=inputs.passport.passport_dir,
            template_id=template_id,
            title=inputs.brief.research_question,
            status=WritingSessionStatus.DRAFTING,
            outline=None,
        )
        repo = writing_repo_factory()
        repo.create(session)
        return _session_to_dto(repo.get(session.id))

    @router.get("/sessions/{session_id}", response_model=WritingSessionDTO)
    def get_session(session_id: uuid.UUID):
        repo = writing_repo_factory()
        session = repo.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="写作会话不存在")
        return _session_to_dto(session)

    @router.post(
        "/sessions/{session_id}/outline",
        response_model=WritingSessionDTO,
    )
    async def generate_outline(
        session_id: uuid.UUID,
        body: GenerateOutlineRequest,
    ):
        repo = writing_repo_factory()
        session = repo.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="写作会话不存在")
        if session.status not in (
            WritingSessionStatus.DRAFTING,
            WritingSessionStatus.OUTLINED,
        ):
            raise HTTPException(
                status_code=409,
                detail=f"大纲不能在 {session.status.value} 状态下生成",
            )

        ideation_repo = ideation_repo_factory()
        try:
            inputs = load_writing_inputs(
                ideation_session_id=session.ideation_session_id or "",
                passport_dir=session.passport_dir or "",
                workspace_path=session.workspace_path,
                repository=ideation_repo,
            )
        except InputError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        agent = outline_agent_factory()
        template_id = body.template_id or session.template_id
        if template_id:
            try:
                template = get_template(template_id)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            template_id = await agent.select_template(
                inputs.brief, inputs.passport.papers
            )
            template = get_template(template_id)

        try:
            outline = await agent.generate_outline(
                session=session,
                brief=inputs.brief,
                template=template,
                papers=inputs.passport.papers,
                outline_hint=inputs.passport.outline_hint,
                claims=inputs.passport.claims,
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        updated = dataclasses.replace(
            session,
            template_id=template_id,
            status=WritingSessionStatus.OUTLINED,
            outline=outline,
        )
        repo.update_session(updated)

        return _session_to_dto(repo.get(session_id))

    @router.post(
        "/sessions/{session_id}/outline/confirm",
        response_model=WritingSessionDTO,
    )
    def confirm_outline(
        session_id: uuid.UUID,
        body: ConfirmOutlineRequest,
    ):
        repo = writing_repo_factory()
        session = repo.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="写作会话不存在")
        if session.outline is None:
            raise HTTPException(status_code=409, detail="大纲尚未生成，无法确认")
        if session.status not in (
            WritingSessionStatus.OUTLINED,
            WritingSessionStatus.WRITING,
        ):
            raise HTTPException(
                status_code=409,
                detail="大纲确认只能在 outlined / writing 状态下进行",
            )
        title = body.title.strip() if body.title else session.title
        updated = dataclasses.replace(
            session,
            title=title or session.title,
            status=WritingSessionStatus.WRITING,
        )
        repo.update_session(updated)
        return _session_to_dto(repo.get(session_id))

    return router


def _template_to_dto(template) -> TemplateDTO:
    return TemplateDTO(
        id=template.id,
        name=template.name,
        description=template.description,
        sections=[
            SectionTemplateDTO(
                id=section.id,
                title=section.title,
                order=section.order,
                guidance=section.guidance,
                target_words={
                    "min": section.target_words_min,
                    "max": section.target_words_max,
                },
                requires_citations=section.requires_citations,
                min_sources=section.min_sources,
            )
            for section in template.sections
        ],
    )


def _section_to_dto(state) -> SectionStateDTO:
    return SectionStateDTO(
        section_id=state.section_id,
        position=state.position,
        status=state.status.value,
        content=state.content,
        word_count=state.word_count,
        verification=state.verification,
        updated_at=state.updated_at.isoformat() if state.updated_at else "",
    )


def _outline_to_dto(outline: Optional[WritingOutline]) -> Optional[WritingOutlineDTO]:
    if outline is None:
        return None
    return WritingOutlineDTO(
        title=outline.title,
        sections=[
            {
                "id": section.id,
                "title": section.title,
                "summary": section.summary,
                "source_keys": list(section.source_keys),
                "order": section.order,
            }
            for section in outline.sections
        ],
        rejected_keys=list(outline.rejected_keys),
    )


def _session_to_dto(session: WritingSession) -> WritingSessionDTO:
    return WritingSessionDTO(
        id=str(session.id),
        workspace_id=session.workspace_id,
        ideation_session_id=session.ideation_session_id,
        passport_dir=session.passport_dir,
        template_id=session.template_id,
        title=session.title,
        status=session.status.value,
        outline=_outline_to_dto(session.outline),
        sections=[_section_to_dto(state) for state in session.sections],
        created_at=session.created_at.isoformat(),
        updated_at=session.updated_at.isoformat(),
    )
