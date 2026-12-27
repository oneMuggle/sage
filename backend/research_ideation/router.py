"""研究构思（选题对话）REST API 路由。

端点：
- POST /start          开始一次新的苏格拉底式选题对话
- POST /turn           追加一轮用户输入并获取 agent 响应
- POST /finalize       基于当前对话生成 RQ Brief
- POST /novelty-check  新颖性核验（Scoop Check，按 RQ Brief 双通道碰撞检索）
- GET  /{id}           获取 session 完整状态（对话 + brief）
"""

from __future__ import annotations

import uuid
from typing import Any, Awaitable, Callable, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.research_ideation.agent import ResearchIdeationAgent
from backend.research_ideation.models import (
    MAX_MAX_TURNS,
    MIN_MAX_TURNS,
    FalsificationPrediction,
    IdeaQuality,
    IdeaQualityAxis,
    IdeationSession,
    IdeationTurn,
    NaiveBaseline,
    RQBrief,
    SeedLiterature,
)
from backend.research_ideation.novelty_check import (
    openalex_search,
    run_novelty_check,
)
from backend.research_ideation.quality_gate import (
    QualityReport,
    build_source_text,
    evaluate_brief_quality,
)
from backend.research_ideation.store import IdeationSessionRepository

# ── Request / Response schemas ────────────────────────────────────────


class StartRequest(BaseModel):
    initial_direction: str
    workspace_id: Optional[str] = None
    max_turns: Optional[int] = Field(default=None, ge=MIN_MAX_TURNS, le=MAX_MAX_TURNS)


class TurnRequest(BaseModel):
    session_id: str
    user_message: str


class ExtendRequest(BaseModel):
    session_id: str
    additional_turns: int = Field(ge=1, le=MAX_MAX_TURNS)


class FinalizeRequest(BaseModel):
    session_id: str


class NoveltyCheckRequest(BaseModel):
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


class FalsificationPredictionDTO(BaseModel):
    minimal_experiment: str
    metric: str
    expected_direction: str
    load_bearing_variable: str
    negative_control: str
    executed: bool = False
    observed_direction: str = ""
    observed_note: str = ""


class NaiveBaselineDTO(BaseModel):
    naive_approach: str
    why_insufficient: str


class IdeaQualityAxisDTO(BaseModel):
    axis: str
    score: int
    evidence: List[str] = Field(default_factory=list)
    rationale: str = ""


class IdeaQualityDTO(BaseModel):
    axes: List[IdeaQualityAxisDTO] = Field(default_factory=list)
    pairwise_wins: int = 0
    pairwise_losses: int = 0


class MethodLineageNodeDTO(BaseModel):
    name: str
    age_years: Optional[int] = None
    provenance: str = ""


class UserDirectionDispositionDTO(BaseModel):
    verdict: str
    reason: str = ""


class GateIssueDTO(BaseModel):
    code: str
    message: str
    blocking: bool = False
    subject: str = ""


class AxisScoreDTO(BaseModel):
    axis: str
    score: int


class QualityReportDTO(BaseModel):
    """选题质量门禁总报告（读时由纯函数重算，不落库）。"""

    verdict: str
    blocking: bool = False
    issues: List[GateIssueDTO] = Field(default_factory=list)
    scores: List[AxisScoreDTO] = Field(default_factory=list)


class RQBriefDTO(BaseModel):
    research_question: str
    hypotheses: List[str]
    key_concepts: List[str]
    method_hints: List[str]
    seed_literature: List[SeedLiteratureDTO]
    user_intent: str
    # ── P2-3：可证伪性与选题质量 ──
    falsification_predictions: List[FalsificationPredictionDTO] = Field(default_factory=list)
    naive_baseline: Optional[NaiveBaselineDTO] = None
    idea_quality: Optional[IdeaQualityDTO] = None
    quality_report: Optional[QualityReportDTO] = None
    # ── M2 P1-4：IdeaSpark 式契约 ──
    bottleneck_statement: str = ""
    method_lineage: List[MethodLineageNodeDTO] = Field(default_factory=list)
    user_direction: str = ""
    excluded_direction: str = ""
    user_direction_disposition: Optional[UserDirectionDispositionDTO] = None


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
    max_turns_ceiling: int = MAX_MAX_TURNS
    created_at: str
    updated_at: str


# ── Router factory ────────────────────────────────────────────────────


def create_ideation_router(
    session_provider: Callable[[], IdeationSessionRepository],
    agent_factory: Callable[[], ResearchIdeationAgent],
    search_fn: Optional[Callable[[Any], Any]] = None,
) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/research-ideation",
        tags=["research-ideation"],
    )
    resolved_search_fn = search_fn or openalex_search

    @router.post("/start", response_model=SessionResponse)
    async def start(body: StartRequest):
        agent = agent_factory()
        try:
            session = await agent.start(
                initial_direction=body.initial_direction,
                workspace_id=body.workspace_id,
                max_turns=body.max_turns,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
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

    @router.post("/extend", response_model=SessionResponse)
    async def extend(body: ExtendRequest):
        """达轮次上限后延展会话（上限协商，替代直接 409 硬停）。"""
        try:
            session_id = uuid.UUID(body.session_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"无效的 session_id: {body.session_id}",
            ) from exc
        agent = agent_factory()
        try:
            session = await agent.extend(session_id, body.additional_turns)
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

    @router.post("/novelty-check")
    async def novelty_check(body: NoveltyCheckRequest):
        """新颖性核验（Scoop Check）：按 RQ Brief 做双通道碰撞检索。

        无 LLM/检索失败时显式降级 status="unverified"（不阻塞）。
        """
        try:
            session_id = uuid.UUID(body.session_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"无效的 session_id: {body.session_id}",
            ) from exc
        repo = session_provider()
        session = repo.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="选题对话不存在")
        brief = session.brief
        if brief is None:
            raise HTTPException(
                status_code=409, detail="选题对话尚未 finalize，无 RQ Brief 可核验"
            )
        agent = agent_factory()
        report = await run_novelty_check(
            brief.research_question,
            brief.key_concepts,
            llm_call=_agent_llm_call(agent),
            search_fn=resolved_search_fn,
        )
        return report.to_dict()

    @router.get("/{session_id}", response_model=SessionResponse)
    async def get_session(session_id: uuid.UUID):
        repo = session_provider()
        session = repo.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="选题对话不存在")
        return _session_to_response(session)

    return router


# ── Serialization helpers ─────────────────────────────────────────────


def _agent_llm_call(
    agent: Any,
) -> Optional[Callable[[str], Awaitable[str]]]:
    """把 agent.llm_client 适配为 novelty_check 需要的单轮 llm_call。"""
    llm_client = getattr(agent, "llm_client", None)
    if llm_client is None:
        return None

    async def _call(prompt: str) -> str:
        response = await llm_client.chat(
            messages=[{"role": "user", "content": prompt}]
        )
        return str(getattr(response, "content", "") or "")

    return _call


def _session_to_response(session: IdeationSession) -> SessionResponse:
    brief_dto = None
    if session.brief is not None:
        # P2-3：质量报告是 brief+turns 的纯函数派生，读时重算（不落库）。
        source_text = build_source_text(
            session.brief,
            session.turns,
            initial_direction=session.initial_direction,
        )
        brief_dto = _brief_to_dto(session.brief, source_text)
    return SessionResponse(
        id=str(session.id),
        workspace_id=session.workspace_id,
        status=session.status.value,
        initial_direction=session.initial_direction,
        turns=[_turn_to_dto(t) for t in session.turns],
        brief=brief_dto,
        max_turns=session.max_turns,
        max_turns_ceiling=MAX_MAX_TURNS,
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


def _brief_to_dto(brief: RQBrief, source_text: str = "") -> RQBriefDTO:
    report = evaluate_brief_quality(brief, source_text)
    return RQBriefDTO(
        research_question=brief.research_question,
        hypotheses=list(brief.hypotheses),
        key_concepts=list(brief.key_concepts),
        method_hints=list(brief.method_hints),
        seed_literature=[_seed_to_dto(s) for s in brief.seed_literature],
        user_intent=brief.user_intent,
        falsification_predictions=[
            _prediction_to_dto(p) for p in brief.falsification_predictions
        ],
        naive_baseline=(
            _naive_baseline_to_dto(brief.naive_baseline)
            if brief.naive_baseline
            else None
        ),
        idea_quality=(
            _idea_quality_to_dto(brief.idea_quality) if brief.idea_quality else None
        ),
        quality_report=_quality_report_to_dto(report),
        bottleneck_statement=brief.bottleneck_statement,
        method_lineage=[
            MethodLineageNodeDTO(
                name=node.name,
                age_years=node.age_years,
                provenance=node.provenance,
            )
            for node in brief.method_lineage
        ],
        user_direction=brief.user_direction,
        excluded_direction=brief.excluded_direction,
        user_direction_disposition=(
            UserDirectionDispositionDTO(
                verdict=brief.user_direction_disposition.verdict,
                reason=brief.user_direction_disposition.reason,
            )
            if brief.user_direction_disposition
            else None
        ),
    )


def _prediction_to_dto(prediction: FalsificationPrediction) -> FalsificationPredictionDTO:
    return FalsificationPredictionDTO(
        minimal_experiment=prediction.minimal_experiment,
        metric=prediction.metric,
        expected_direction=prediction.expected_direction,
        load_bearing_variable=prediction.load_bearing_variable,
        negative_control=prediction.negative_control,
        executed=prediction.executed,
        observed_direction=prediction.observed_direction,
        observed_note=prediction.observed_note,
    )


def _naive_baseline_to_dto(baseline: NaiveBaseline) -> NaiveBaselineDTO:
    return NaiveBaselineDTO(
        naive_approach=baseline.naive_approach,
        why_insufficient=baseline.why_insufficient,
    )


def _idea_quality_to_dto(quality: IdeaQuality) -> IdeaQualityDTO:
    return IdeaQualityDTO(
        axes=[_axis_to_dto(a) for a in quality.axes],
        pairwise_wins=quality.pairwise_wins,
        pairwise_losses=quality.pairwise_losses,
    )


def _axis_to_dto(axis: IdeaQualityAxis) -> IdeaQualityAxisDTO:
    return IdeaQualityAxisDTO(
        axis=axis.axis,
        score=axis.score,
        evidence=list(axis.evidence),
        rationale=axis.rationale,
    )


def _quality_report_to_dto(report: QualityReport) -> QualityReportDTO:
    return QualityReportDTO(
        verdict=report.verdict,
        blocking=report.blocking,
        issues=[
            GateIssueDTO(
                code=issue.code,
                message=issue.message,
                blocking=issue.blocking,
                subject=issue.subject,
            )
            for issue in report.issues
        ],
        scores=[
            AxisScoreDTO(axis=axis, score=score)
            for axis, score in report.idea_quality.scores
        ],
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
