"""研究构思（选题对话）REST API 路由。

四个端点：
- POST /start      开始一次新的苏格拉底式选题对话
- POST /turn       追加一轮用户输入并获取 agent 响应
- POST /finalize   基于当前对话生成 RQ Brief
- GET  /{id}       获取 session 完整状态（对话 + brief）
"""

from __future__ import annotations

import uuid
from typing import Callable, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.research_ideation.agent import ResearchIdeationAgent
from backend.research_ideation.models import (
    IdeationSession,
    IdeationTurn,
    RQBrief,
    SeedLiterature,
)
from backend.research_ideation.store import IdeationSessionRepository

# ── Request / Response schemas ────────────────────────────────────────


class StartRequest(BaseModel):
    initial_direction: str
    workspace_id: Optional[str] = None


class TurnRequest(BaseModel):
    session_id: str
    user_message: str


class FinalizeRequest(BaseModel):
    session_id: str


class SeedLiteratureDTO(BaseModel):
    title: str
    authors: List[str]
    year: Optional[int]
    url: Optional[str]
    relevance_note: str
    is_verified: bool = False
    verified_paper_key: Optional[str] = None
    verified_url: Optional[str] = None


class RQBriefDTO(BaseModel):
    research_question: str
    hypotheses: List[str]
    key_concepts: List[str]
    method_hints: List[str]
    seed_literature: List[SeedLiteratureDTO]
    user_intent: str


class IdeationTurnDTO(BaseModel):
    role: str
    content: str
    turn_number: int
    detected_intent: Optional[str]


class SessionResponse(BaseModel):
    id: str
    workspace_id: Optional[str]
    status: str
    initial_direction: str
    turns: List[IdeationTurnDTO]
    brief: Optional[RQBriefDTO]
    max_turns: int
    created_at: str
    updated_at: str


# ── Router factory ────────────────────────────────────────────────────


def create_ideation_router(
    session_provider: Callable[[], IdeationSessionRepository],
    agent_factory: Callable[[], ResearchIdeationAgent],
) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/research-ideation",
        tags=["research-ideation"],
    )

    @router.post("/start", response_model=SessionResponse)
    async def start(body: StartRequest):
        agent = agent_factory()
        session = await agent.start(
            initial_direction=body.initial_direction,
            workspace_id=body.workspace_id,
        )
        return _session_to_response(session)

    @router.post("/turn", response_model=SessionResponse)
    async def turn(body: TurnRequest):
        try:
            session_id = uuid.UUID(body.session_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"无效的 session_id: {body.session_id}",
            ) from exc
        agent = agent_factory()
        try:
            session = await agent.turn(session_id, body.user_message)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _session_to_response(session)

    @router.post("/finalize", response_model=SessionResponse)
    async def finalize(body: FinalizeRequest):
        try:
            session_id = uuid.UUID(body.session_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"无效的 session_id: {body.session_id}",
            ) from exc
        agent = agent_factory()
        try:
            session = await agent.finalize(session_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _session_to_response(session)

    @router.get("/{session_id}", response_model=SessionResponse)
    async def get_session(session_id: uuid.UUID):
        repo = session_provider()
        session = repo.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="选题对话不存在")
        return _session_to_response(session)

    return router


# ── Serialization helpers ─────────────────────────────────────────────


def _session_to_response(session: IdeationSession) -> SessionResponse:
    return SessionResponse(
        id=str(session.id),
        workspace_id=session.workspace_id,
        status=session.status.value,
        initial_direction=session.initial_direction,
        turns=[_turn_to_dto(t) for t in session.turns],
        brief=_brief_to_dto(session.brief) if session.brief else None,
        max_turns=session.max_turns,
        created_at=session.created_at.isoformat(),
        updated_at=session.updated_at.isoformat(),
    )


def _turn_to_dto(turn: IdeationTurn) -> IdeationTurnDTO:
    return IdeationTurnDTO(
        role=turn.role,
        content=turn.content,
        turn_number=turn.turn_number,
        detected_intent=turn.detected_intent,
    )


def _brief_to_dto(brief: RQBrief) -> RQBriefDTO:
    return RQBriefDTO(
        research_question=brief.research_question,
        hypotheses=list(brief.hypotheses),
        key_concepts=list(brief.key_concepts),
        method_hints=list(brief.method_hints),
        seed_literature=[_seed_to_dto(s) for s in brief.seed_literature],
        user_intent=brief.user_intent,
    )


def _seed_to_dto(seed: SeedLiterature) -> SeedLiteratureDTO:
    return SeedLiteratureDTO(
        title=seed.title,
        authors=list(seed.authors),
        year=seed.year,
        url=seed.url,
        relevance_note=seed.relevance_note,
        is_verified=seed.is_verified,
        verified_paper_key=seed.verified_paper_key,
        verified_url=seed.verified_url,
    )
