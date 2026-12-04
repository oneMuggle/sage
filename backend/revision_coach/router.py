"""修订教练 REST API 路由。

端点：
- POST /start           开启修订会话（第 1 轮）
- POST /turn            作者发言，教练回应
- POST /complete-round  结束当前轮次并生成 delta 摘要
- POST /next-round      开启下一轮修订（受 2 轮硬上限约束）
- GET  /{session_id}    查询会话状态

会话保存在进程内存中（本机单用户场景），不落盘。
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.orchestration._lazy_lock import LazyLock

from .coach import CoachError, coach_turn, complete_round, next_round, start_session
from .models import LLMCallable, RevisionSession


class StartCoachRequest(BaseModel):
    project_id: str
    paper_title: str = ""
    roadmap: List[str] = Field(default_factory=list)


class CoachTurnRequest(BaseModel):
    session_id: str
    message: str


class CompleteRoundRequest(BaseModel):
    session_id: str
    addressed_titles: List[str] = Field(default_factory=list)


class SessionRequest(BaseModel):
    session_id: str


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
    roadmap: List[str] = Field(default_factory=list)
    turns: List[CoachTurnDTO] = Field(default_factory=list)
    rounds: List[RevisionRoundDTO] = Field(default_factory=list)
    created_at: str
    updated_at: str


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

    return router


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
        roadmap=data["roadmap"],
        turns=[CoachTurnDTO(**turn) for turn in data["turns"]],
        rounds=[RevisionRoundDTO(**round_) for round_ in data["rounds"]],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
    )


__all__ = [
    "CoachTurnDTO",
    "CoachTurnRequest",
    "CompleteRoundRequest",
    "RevisionRoundDTO",
    "RevisionSessionDTO",
    "SessionRequest",
    "SessionStore",
    "StartCoachRequest",
    "create_revision_coach_router",
]
