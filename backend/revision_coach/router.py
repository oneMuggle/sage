"""修订教练 REST API 路由。

端点：
- POST /start                  开启修订会话（第 1 轮）
- POST /turn                   作者发言，教练回应
- POST /patches                作者提议一条修订补丁（P1-3）
- POST /patches/{id}/apply     把补丁应用到稿件，返回新稿件与更新后的会话
- POST /complete-round         结束当前轮次并生成 delta 摘要
- POST /next-round             开启下一轮修订（受 2 轮硬上限约束）
- GET  /{session_id}           查询会话状态
- POST /{session_id}/rr-matrix 构建 R&R 追溯矩阵（确定性：路线图项→补丁→复验）

会话保存在进程内存中（本机单用户场景），不落盘；补丁应用结果通过响应
返回给调用方（前端写回 store.draft）。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.orchestration._lazy_lock import LazyLock
from backend.research_pipeline.pipeline_state_machine import MAX_REVISION_ROUNDS

from .coach import CoachError, coach_turn, complete_round, next_round, start_session
from .drift import DriftDisposition, assess_revision_drift
from .models import LLMCallable, RevisionSession
from .patches import apply_patch, propose_patch
from .rr_matrix import build_rr_matrix


class StartCoachRequest(BaseModel):
    project_id: str
    paper_title: str = ""
    roadmap: List[str] = Field(default_factory=list)
    max_rounds: Optional[int] = Field(default=None, ge=1, le=5)


class CoachTurnRequest(BaseModel):
    session_id: str
    message: str


class CompleteRoundRequest(BaseModel):
    session_id: str
    addressed_titles: List[str] = Field(default_factory=list)


class ProposePatchRequest(BaseModel):
    session_id: str
    old_text: str
    new_text: str
    roadmap_item: str = ""
    rationale: str = ""


class ApplyPatchRequest(BaseModel):
    session_id: str
    draft: str


class SessionRequest(BaseModel):
    session_id: str


class PatchDTO(BaseModel):
    id: str
    round_number: int
    roadmap_item: str
    old_text: str
    new_text: str
    rationale: str
    applied: bool
    created_at: str
    applied_at: Optional[str] = None


class CoachTurnDTO(BaseModel):
    role: str
    content: str
    turn_number: int
    created_at: str


class RevisionRoundDTO(BaseModel):
    round_number: int
    started_at: str
    ended_at: Optional[str] = None
    addressed_titles: List[str] = Field(default_factory=list)
    delta_summary: str


class RevisionSessionDTO(BaseModel):
    id: str
    project_id: str
    paper_title: str
    status: str
    current_round: int
    max_rounds: int = MAX_REVISION_ROUNDS
    roadmap: List[str] = Field(default_factory=list)
    turns: List[CoachTurnDTO] = Field(default_factory=list)
    rounds: List[RevisionRoundDTO] = Field(default_factory=list)
    patches: List[PatchDTO] = Field(default_factory=list)
    created_at: str
    updated_at: str


class ApplyPatchResponse(BaseModel):
    session: RevisionSessionDTO
    draft: str


class RrFindingInput(BaseModel):
    role: str = ""
    severity: str = ""
    title: str = ""
    evidence: str = ""
    evidence_ok: bool = True


class DriftDispositionInput(BaseModel):
    """漂移处置记录输入（kind + old_text 匹配 finding）。"""

    kind: str
    old_text: str
    action: str
    reason: str = Field(default="", max_length=2000)


class RrMatrixRequest(BaseModel):
    draft: str = ""
    findings: List[RrFindingInput] = Field(default_factory=list)
    #: 修订前稿件；提供时附带修订防漂移评估（drift）。宽容 null（旧客户端）。
    previous_draft: Optional[str] = ""
    drift_dispositions: Optional[List[DriftDispositionInput]] = None


class DriftCheckRequest(BaseModel):
    """独立漂移检查请求（确定性，无 LLM）。"""

    old_draft: str
    new_draft: str
    dispositions: List[DriftDispositionInput] = Field(default_factory=list)


class RrMatrixItemDTO(BaseModel):
    item: str
    priority: int
    patches_total: int
    patches_applied: int
    rounds: List[int] = Field(default_factory=list)
    status: str
    verified: Optional[bool] = None
    detail: str = ""


class RrMatrixResponse(BaseModel):
    items: List[RrMatrixItemDTO] = Field(default_factory=list)
    summary: Dict[str, int] = Field(default_factory=dict)
    findings_check: Optional[Dict[str, int]] = None
    drift: Optional[Dict[str, Any]] = None


class SessionStore:
    """内存会话仓库。"""

    def __init__(self) -> None:
        self._sessions: Dict[str, RevisionSession] = {}
        # 懒建锁：router 工厂在 main.py import 期调用，此时 py3.8（win7）
        # 尚无运行中的 event loop，构造 asyncio.Lock() 会直接 RuntimeError。
        self._lock = LazyLock()

    async def save(self, session: RevisionSession) -> RevisionSession:
        async with self._lock:
            self._sessions[session.id] = session
        return session

    async def get(self, session_id: str) -> Optional[RevisionSession]:
        async with self._lock:
            return self._sessions.get(session_id)


def create_revision_coach_router(
    llm_provider: Callable[[], LLMCallable],
    store: Optional[SessionStore] = None,
) -> APIRouter:
    """创建修订教练路由。

    Parameters
    ----------
    llm_provider
        返回 LLM 调用函数的工厂。工厂抛错时映射为 503。
    store
        会话仓库。缺省时创建内存实现。
    """
    session_store = store or SessionStore()
    router = APIRouter(
        prefix="/api/v1/revision-coach",
        tags=["revision-coach"],
    )

    def _resolve_llm() -> Optional[LLMCallable]:
        try:
            return llm_provider()
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"LLM 不可用: {exc}") from exc

    @router.post("/start", response_model=RevisionSessionDTO)
    async def start(body: StartCoachRequest):
        llm_call = _resolve_llm()
        session = await start_session(
            project_id=body.project_id,
            paper_title=body.paper_title,
            roadmap=body.roadmap,
            llm_call=llm_call,
            max_rounds=(
                body.max_rounds if body.max_rounds is not None else MAX_REVISION_ROUNDS
            ),
        )
        await session_store.save(session)
        return _to_response(session)

    @router.post("/turn", response_model=RevisionSessionDTO)
    async def turn(body: CoachTurnRequest):
        session = await _require_session(session_store, body.session_id)
        llm_call = _resolve_llm()
        try:
            updated = await coach_turn(session, body.message, llm_call)
        except CoachError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await session_store.save(updated)
        return _to_response(updated)

    @router.post("/complete-round", response_model=RevisionSessionDTO)
    async def complete(body: CompleteRoundRequest):
        session = await _require_session(session_store, body.session_id)
        llm_call = _resolve_llm()
        try:
            updated = await complete_round(
                session,
                addressed_titles=body.addressed_titles,
                llm_call=llm_call,
            )
        except CoachError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await session_store.save(updated)
        return _to_response(updated)

    @router.post("/patches", response_model=RevisionSessionDTO)
    async def propose(body: ProposePatchRequest):
        session = await _require_session(session_store, body.session_id)
        try:
            updated = propose_patch(
                session,
                old_text=body.old_text,
                new_text=body.new_text,
                roadmap_item=body.roadmap_item,
                rationale=body.rationale,
            )
        except CoachError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await session_store.save(updated)
        return _to_response(updated)

    @router.post("/patches/{patch_id}/apply", response_model=ApplyPatchResponse)
    async def apply(patch_id: str, body: ApplyPatchRequest):
        session = await _require_session(session_store, body.session_id)
        try:
            updated, new_draft = apply_patch(session, patch_id, body.draft)
        except CoachError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await session_store.save(updated)
        return ApplyPatchResponse(session=_to_response(updated), draft=new_draft)

    @router.post("/next-round", response_model=RevisionSessionDTO)
    async def advance(body: SessionRequest):
        session = await _require_session(session_store, body.session_id)
        try:
            updated = next_round(session)
        except CoachError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await session_store.save(updated)
        return _to_response(updated)

    @router.get("/{session_id}", response_model=RevisionSessionDTO)
    async def get_session(session_id: str):
        session = await _require_session(session_store, session_id)
        return _to_response(session)

    @router.post("/{session_id}/rr-matrix", response_model=RrMatrixResponse)
    async def rr_matrix(session_id: str, body: RrMatrixRequest):
        session = await _require_session(session_store, session_id)
        dispositions = _to_dispositions(body.drift_dispositions or [])
        matrix = build_rr_matrix(
            session,
            draft=body.draft,
            findings=body.findings,
            previous_draft=body.previous_draft or "",
            drift_dispositions=dispositions,
        )
        return RrMatrixResponse(
            items=[RrMatrixItemDTO(**item.to_dict()) for item in matrix.items],
            summary=matrix.summary,
            findings_check=matrix.findings_check,
            drift=matrix.drift,
        )

    @router.post("/drift-check")
    async def drift_check(body: DriftCheckRequest):
        """独立漂移检查：断言强度梯子 + 数字/引用 token 守恒 + 处置状态。"""
        return assess_revision_drift(
            body.old_draft,
            body.new_draft,
            _to_dispositions(body.dispositions),
        )

    return router


def _to_dispositions(
    items: List[DriftDispositionInput],
) -> List[DriftDisposition]:
    return [
        DriftDisposition(
            kind=item.kind,
            old_text=item.old_text,
            action=item.action,
            reason=item.reason,
        )
        for item in items
    ]


async def _require_session(
    store: SessionStore,
    session_id: str,
) -> RevisionSession:
    session = await store.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"修订会话不存在: {session_id}")
    return session


def _to_response(session: RevisionSession) -> RevisionSessionDTO:
    data = session.to_dict()
    return RevisionSessionDTO(
        id=data["id"],
        project_id=data["project_id"],
        paper_title=data["paper_title"],
        status=data["status"],
        current_round=data["current_round"],
        max_rounds=data.get("max_rounds", MAX_REVISION_ROUNDS),
        roadmap=data["roadmap"],
        turns=[CoachTurnDTO(**turn) for turn in data["turns"]],
        rounds=[RevisionRoundDTO(**round_) for round_ in data["rounds"]],
        patches=[PatchDTO(**patch) for patch in data["patches"]],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
    )


__all__ = [
    "ApplyPatchRequest",
    "ApplyPatchResponse",
    "CoachTurnDTO",
    "CoachTurnRequest",
    "CompleteRoundRequest",
    "DriftCheckRequest",
    "DriftDispositionInput",
    "PatchDTO",
    "ProposePatchRequest",
    "RevisionRoundDTO",
    "RevisionSessionDTO",
    "SessionRequest",
    "SessionStore",
    "StartCoachRequest",
    "create_revision_coach_router",
]
