"""科研流水线 REST API 路由。

端点：
- POST   /init             初始化流水线
- GET    /{project_id}     查询流水线状态
- POST   /{project_id}/advance    推进到下一阶段
- POST   /{project_id}/integrity-check   运行 7 模式失败清单检查

流水线状态保存在进程内存中（本机单用户场景），不落盘。
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.orchestration._lazy_lock import LazyLock

from .checkpoints import (
    CheckpointError,
    advance_pipeline,
    init_pipeline,
)
from .integrity_modes import (
    IntegrityModesReport,
    ModeCheckResult,
    run_all_modes,
)
from .models import (
    CheckpointRecord,
    LLMCallable,
    PipelineStage,
    PipelineState,
)
from .pipeline_state_machine import (
    InvalidPipelineTransition,
    get_next_stage,
)


class InitPipelineRequest(BaseModel):
    project_id: str
    start_stage: Optional[str] = None


class AdvanceRequest(BaseModel):
    target_stage: Optional[str] = None
    decision: Optional[str] = None
    integrity_passed: Optional[bool] = None


class IntegrityCheckRequest(BaseModel):
    paper_content: str
    stage: str = ""


class CheckpointDTO(BaseModel):
    id: str
    project_id: str
    stage: str
    status: str
    created_at: str
    confirmed_at: Optional[str] = None
    user_decision: Optional[str] = None
    revision_round: int = 0


class PipelineStateDTO(BaseModel):
    project_id: str
    current_stage: str
    status: str
    revision_round: int
    checkpoints: List[CheckpointDTO] = Field(default_factory=list)
    created_at: str
    updated_at: str
    next_stage_hint: Optional[str] = None


class ModeVerdictDTO(BaseModel):
    mode: str
    verdict: str
    reasoning: str
    checked_at: str


class IntegrityCheckResponse(BaseModel):
    passed: bool
    has_suspected: bool
    failure_count: int
    suspected_count: int
    results: List[ModeVerdictDTO] = Field(default_factory=list)


class StateStore:
    """内存流水线状态仓库。"""

    def __init__(self) -> None:
        self._states: Dict[str, PipelineState] = {}
        # 懒建锁：router 工厂在 main.py import 期调用，此时 py3.8（win7）
        # 尚无运行中的 event loop，构造 asyncio.Lock() 会直接 RuntimeError。
        self._lock = LazyLock()

    async def save(self, state: PipelineState) -> PipelineState:
        async with self._lock:
            self._states[state.project_id] = state
        return state

    async def get(self, project_id: str) -> Optional[PipelineState]:
        async with self._lock:
            return self._states.get(project_id)


def create_research_pipeline_router(
    llm_provider: Optional[Callable[[], LLMCallable]] = None,
    store: Optional[StateStore] = None,
) -> APIRouter:
    """创建流水线路由。

    Parameters
    ----------
    llm_provider
        完整性检查（7 模式）所需的 LLM 判定函数工厂。
        未提供时完整性检查端点会以无 judge 模式返回 SUSPECTED。
    store
        流水线状态仓库。缺省时创建内存实现。
    """
    state_store = store or StateStore()
    router = APIRouter(
        prefix="/api/v1/research-pipeline",
        tags=["research-pipeline"],
    )

    def _resolve_llm() -> Optional[LLMCallable]:
        if llm_provider is None:
            return None
        try:
            return llm_provider()
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"LLM 不可用: {exc}") from exc

    @router.post("/init", response_model=PipelineStateDTO)
    async def init(body: InitPipelineRequest):
        start_stage = _parse_stage(body.start_stage) if body.start_stage else PipelineStage.IDEATION
        state = init_pipeline(project_id=body.project_id, start_stage=start_stage)
        await state_store.save(state)
        return _to_state_response(state)

    @router.get("/{project_id}", response_model=PipelineStateDTO)
    async def get_state(project_id: str):
        state = await _require_state(state_store, project_id)
        return _to_state_response(state)

    @router.post("/{project_id}/advance", response_model=PipelineStateDTO)
    async def advance(project_id: str, body: AdvanceRequest):
        state = await _require_state(state_store, project_id)
        try:
            target_stage = _resolve_target_stage(state, body)
            updated = advance_pipeline(state, target_stage, user_decision=body.decision)
        except (InvalidPipelineTransition, CheckpointError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await state_store.save(updated)
        return _to_state_response(updated)

    @router.post(
        "/{project_id}/integrity-check",
        response_model=IntegrityCheckResponse,
    )
    async def integrity_check(project_id: str, body: IntegrityCheckRequest):
        await _require_state(state_store, project_id)
        llm_judge = _resolve_llm()
        report = await run_all_modes(
            paper_content=body.paper_content,
            stage=body.stage,
            llm_judge=llm_judge,
        )
        return _to_integrity_response(report)

    return router


async def _require_state(
    store: StateStore,
    project_id: str,
) -> PipelineState:
    state = await store.get(project_id)
    if state is None:
        raise HTTPException(
            status_code=404, detail=f"流水线未初始化: {project_id}"
        )
    return state


def _parse_stage(raw: str) -> PipelineStage:
    try:
        return PipelineStage(raw)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"未知流水线阶段: {raw}"
        ) from exc


def _resolve_target_stage(
    state: PipelineState, body: AdvanceRequest
) -> PipelineStage:
    """显式 target 优先；否则调用 ``get_next_stage`` 基于 decision/integrity_passed 推断。"""
    if body.target_stage is not None:
        return _parse_stage(body.target_stage)
    try:
        return get_next_stage(
            state.current_stage,
            decision=body.decision,
            integrity_passed=body.integrity_passed,
        )
    except InvalidPipelineTransition as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _to_state_response(state: PipelineState) -> PipelineStateDTO:
    data = state.to_dict()
    next_stage_hint: Optional[str] = None
    try:
        next_stage_hint = get_next_stage(state.current_stage).value
    except InvalidPipelineTransition:
        next_stage_hint = None
    return PipelineStateDTO(
        project_id=data["project_id"],
        current_stage=data["current_stage"],
        status=data["status"],
        revision_round=data["revision_round"],
        checkpoints=[_checkpoint_dto(cp) for cp in data["checkpoints"]],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
        next_stage_hint=next_stage_hint,
    )


def _checkpoint_dto(cp):
    data = cp.to_dict() if isinstance(cp, CheckpointRecord) else cp
    return CheckpointDTO(
        id=data["id"],
        project_id=data["project_id"],
        stage=data["stage"],
        status=data["status"],
        created_at=data["created_at"],
        confirmed_at=data.get("confirmed_at"),
        user_decision=data.get("user_decision"),
        revision_round=data.get("revision_round", 0),
    )


def _to_integrity_response(report: IntegrityModesReport) -> IntegrityCheckResponse:
    return IntegrityCheckResponse(
        passed=report.passed,
        has_suspected=report.has_suspected,
        failure_count=len(report.failures),
        suspected_count=len(report.suspected),
        results=[_mode_verdict_dto(r) for r in report.results],
    )


def _mode_verdict_dto(result: ModeCheckResult) -> ModeVerdictDTO:
    data = result.to_dict()
    return ModeVerdictDTO(
        mode=data["mode"],
        verdict=data["verdict"],
        reasoning=data["reasoning"],
        checked_at=data["checked_at"],
    )


__all__ = [
    "AdvanceRequest",
    "CheckpointDTO",
    "InitPipelineRequest",
    "IntegrityCheckRequest",
    "IntegrityCheckResponse",
    "ModeVerdictDTO",
    "PipelineStateDTO",
    "StateStore",
    "create_research_pipeline_router",
]
