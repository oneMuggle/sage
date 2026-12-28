"""科研流水线 REST API 路由。

端点：
- POST   /init                                      初始化流水线（幂等）
- GET    /{project_id}                              查询流水线状态
- POST   /{project_id}/checkpoints/{cp_id}/confirm  确认当前阶段 checkpoint
- POST   /{project_id}/checkpoints/{cp_id}/skip     跳过当前阶段 checkpoint（需理由）
- POST   /{project_id}/advance                      推进到下一阶段（要求当前阶段已决策）
- POST   /{project_id}/integrity-check              运行 7 模式失败清单检查
- POST   /standalone/integrity-check                单环节：7 模式完整性检查（不要求已初始化）
- POST   /standalone/citation-check                 单环节：引用检查（确定性，无 LLM）
- POST   /standalone/fact-check                     单环节：fact-check（逐条 claim 对照文献池验证）
- GET    /{project_id}/planning-outline             读取规划阶段章节大纲（持久化）
- PUT    /{project_id}/planning-outline             保存规划阶段章节大纲（持久化）
- GET    /{project_id}/process-record               确定性过程记录（过程日志 + 修订/审稿轨迹）
- POST   /{project_id}/process-record               过程记录 + 可选 AI 自省摘要（LLM）

状态通过 store 持久化：默认内存 ``StateStore``；``main.py`` 注入 SQLite
仓储（``SqliteStateStore``），重启后状态不丢。
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Tuple,
)

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from backend.orchestration._lazy_lock import LazyLock
from backend.research_writing.references import (
    check_draft_citations,
    normalize_citation_style,
)

logger = logging.getLogger(__name__)

from .artifacts import (
    ArtifactRecord,
    ArtifactStore,
    MemoryArtifactStore,
    passport_corpus,
    passport_paper_keys,
)
from .checkpoints import (
    CheckpointError,
    advance_pipeline,
    confirm_stage_checkpoint,
    find_current_checkpoint,
    init_pipeline,
    reopen_stage,
    skip_stage_checkpoint,
)
from .flex_router import create_pipeline_flex_router
from .handoff import validate_stage_kind
from .integrity_modes import run_all_modes
from .integrity_router import (
    GroundingDTO,
    IntegrityCheckResponse,
    IntegrityReportStore,
    ModeVerdictDTO,
    create_integrity_override_router,
    record_integrity_artifact,
    to_integrity_response,
)
from .models import (
    LLMCallable,
    PipelineStage,
    PipelineState,
)
from .outline_router import create_planning_outline_router
from .passport_router import register_passport_endpoints
from .passport_store import MemoryResetBoundaryStore
from .pipeline_state_machine import (
    MAX_REVISION_ROUNDS,
    MAX_REVISION_ROUNDS_CEILING,
    MIN_REVISION_ROUNDS,
    InvalidPipelineTransition,
    get_next_stage,
)
from .process_record_router import create_process_record_router
from .standalone_fact_check import create_standalone_fact_check_router
from .state_dto import CheckpointDTO, PipelineStateDTO, to_state_response as _to_state_response


class PipelineStore(Protocol):
    """流水线状态仓库协议（内存与 SQLite 实现同构）。"""

    async def save(self, state: PipelineState) -> PipelineState: ...

    async def get(self, project_id: str) -> Optional[PipelineState]: ...

    async def mutate(
        self, project_id: str, mutate_fn, *, replace_checkpoints: bool = False
    ) -> Optional[PipelineState]:
        """事务内 read-modify-write：``mutate_fn(Optional[state]) -> Optional[state]``。"""
        ...


class ResetBoundaryStore(Protocol):
    """reset-boundary 账本仓库协议（内存与 SQLite 实现同构）。"""

    async def list_entries(self, project_id: str) -> List[Dict[str, Any]]: ...

    async def append_boundary(
        self, project_id: str, fields: Mapping[str, Any]
    ) -> Tuple[Dict[str, Any], int]: ...

    async def consume(
        self,
        project_id: str,
        seed_entries: Sequence[Mapping[str, Any]],
        boundary_hash: str,
        resume_fields: Mapping[str, Any],
    ) -> Tuple[Dict[str, Any], int]: ...


class RecordArtifactRequest(BaseModel):
    stage: str
    kind: str
    path: Optional[str] = None
    sha256: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


class ArtifactDTO(BaseModel):
    id: str
    project_id: str
    stage: str
    kind: str
    path: Optional[str] = None
    sha256: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    created_at: str


class ArtifactListResponse(BaseModel):
    artifacts: List[ArtifactDTO] = Field(default_factory=list)


class InitPipelineRequest(BaseModel):
    project_id: str
    start_stage: Optional[str] = None
    max_revision_rounds: Optional[int] = None


class AdvanceRequest(BaseModel):
    target_stage: Optional[str] = None
    decision: Optional[str] = None
    integrity_passed: Optional[bool] = None


class ReopenRequest(BaseModel):
    target_stage: str
    reason: Optional[str] = None


class ResetPipelineRequest(BaseModel):
    start_stage: Optional[str] = None
    max_revision_rounds: Optional[int] = None


class ConfirmCheckpointRequest(BaseModel):
    decision: Optional[str] = None
    note: Optional[str] = None


class SkipCheckpointRequest(BaseModel):
    reason: str


class IntegrityCheckRequest(BaseModel):
    paper_content: str
    stage: str = ""
    #: 是否用项目最新护照的文献池做确定性引用接地（默认开启）。
    ground_with_passport: bool = True


class StandaloneIntegrityCheckRequest(BaseModel):
    """单环节完整性检查请求（不要求流水线已初始化）。"""

    paper_content: str
    stage: str = ""
    #: 可选：项目 ID；提供时用其最新护照文献池做引用接地。
    project_id: Optional[str] = None
    ground_with_passport: bool = True


class StandaloneCitationCheckRequest(BaseModel):
    """单环节引用检查请求（确定性，无 LLM）。"""

    draft: str
    #: 可选：项目 ID；提供时用其最新护照文献池校验引用键。
    project_id: Optional[str] = None
    style: str = "apa"


class StandaloneCitationCheckResponse(BaseModel):
    checked: bool
    style: str
    paper_count: int
    citation_count: int
    cited_keys: List[str] = Field(default_factory=list)
    unknown_keys: List[str] = Field(default_factory=list)
    uncited_keys: List[str] = Field(default_factory=list)
    references: List[str] = Field(default_factory=list)


class StateStore:
    """内存流水线状态仓库（测试/无持久化场景的默认实现）。"""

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

    async def mutate(
        self, project_id: str, mutate_fn, *, replace_checkpoints: bool = False
    ) -> Optional[PipelineState]:
        async with self._lock:
            updated = mutate_fn(self._states.get(project_id))
            if updated is not None:
                self._states[project_id] = updated
                return updated
            return self._states.get(project_id)


def _default_outline_store():
    """规划大纲缺省仓储：SQLite（按请求惰性建库；测试可注入内存/临时库）。"""
    from backend.data.database import get_database

    from .outline_store import PlanningOutlineRepository

    repo = PlanningOutlineRepository(get_database())
    repo.ensure_schema()
    return repo


def _default_writing_statuses_lister(workspace_id: str) -> List[str]:
    """入口建议探测：按项目（workspace_id）列出写作会话状态（fail-open）。"""
    try:
        from backend.data.database import get_database
        from backend.research_writing.store import WritingSessionRepository

        repo = WritingSessionRepository(get_database())
        repo.ensure_schema()
        return [
            session.status.value
            for session in repo.list_sessions_by_workspace_id(workspace_id)
        ]
    except Exception:  # noqa: BLE001 — 探测 fail-open，不影响建议返回
        return []


def create_research_pipeline_router(
    llm_provider: Optional[Callable[[], LLMCallable]] = None,
    store: Optional[PipelineStore] = None,
    store_factory: Optional[Callable[[], PipelineStore]] = None,
    artifact_store: Optional[ArtifactStore] = None,
    artifact_store_factory: Optional[Callable[[], ArtifactStore]] = None,
    reset_boundary_store: Optional[ResetBoundaryStore] = None,
    reset_boundary_store_factory: Optional[
        Callable[[], ResetBoundaryStore]
    ] = None,
    passport_root_factory: Optional[Callable[[], Path]] = None,
    outline_store: Optional[Any] = None,
    outline_store_factory: Optional[Callable[[], Any]] = None,
    writing_statuses_lister: Optional[Callable[[str], List[str]]] = None,
) -> APIRouter:
    """创建流水线路由。

    Parameters
    ----------
    llm_provider
        完整性检查（7 模式）所需的 LLM 判定函数工厂。
        未提供时完整性检查端点会以无 judge 模式返回 SUSPECTED。
    store
        流水线状态仓库（测试注入）。缺省时使用内存实现。
    store_factory
        懒加载仓库工厂（生产路径由 main.py 注入 SQLite 仓储）。
        与 ``store`` 同时提供时以 ``store`` 为准。
    """
    state_store: Optional[PipelineStore] = store
    if state_store is None and store_factory is None:
        state_store = StateStore()

    def _store() -> PipelineStore:
        nonlocal state_store
        if state_store is None:
            assert store_factory is not None
            state_store = store_factory()
        return state_store

    artifact_state: Optional[ArtifactStore] = artifact_store
    if artifact_state is None and artifact_store_factory is None:
        artifact_state = MemoryArtifactStore()

    def _artifact_store() -> ArtifactStore:
        nonlocal artifact_state
        if artifact_state is None:
            assert artifact_store_factory is not None
            artifact_state = artifact_store_factory()
        return artifact_state

    boundary_state: Optional[ResetBoundaryStore] = reset_boundary_store
    if boundary_state is None and reset_boundary_store_factory is None:
        boundary_state = MemoryResetBoundaryStore()

    def _reset_store() -> ResetBoundaryStore:
        nonlocal boundary_state
        if boundary_state is None:
            assert reset_boundary_store_factory is not None
            boundary_state = reset_boundary_store_factory()
        return boundary_state

    passport_root_state: Optional[Path] = None

    def _passport_root() -> Path:
        nonlocal passport_root_state
        if passport_root_state is None:
            if passport_root_factory is not None:
                passport_root_state = Path(passport_root_factory())
            else:
                passport_root_state = (
                    Path(tempfile.gettempdir()) / "sage-research-passports"
                )
        return passport_root_state

    outline_state: Optional[Any] = outline_store
    outline_factory = outline_store_factory or _default_outline_store

    def _outline_store():
        nonlocal outline_state
        if outline_state is None:
            outline_state = outline_factory()
        return outline_state

    router = APIRouter(
        prefix="/api/v1/research-pipeline",
        tags=["research-pipeline"],
    )
    integrity_reports = IntegrityReportStore()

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
        store_impl = _store()
        start_stage = (
            _parse_stage(body.start_stage)
            if body.start_stage
            else PipelineStage.IDEATION
        )

        max_revision_rounds = _parse_max_revision_rounds(body.max_revision_rounds)

        def _init_if_absent(state: Optional[PipelineState]) -> PipelineState:
            if state is not None:
                return state  # 已初始化：幂等，不覆盖并发写入的新状态
            return init_pipeline(
                project_id=body.project_id,
                start_stage=start_stage,
                max_revision_rounds=max_revision_rounds,
            )

        state = await store_impl.mutate(body.project_id, _init_if_absent)
        return _to_state_response(state)

    # ── 单环节独立模式（不要求流水线已初始化）────────────────────────────
    # 必须注册在 `/{project_id}/...` 路由之前——`/standalone/integrity-check`
    # 与 `/{project_id}/integrity-check` 形状相同，FastAPI 按注册顺序匹配。

    @router.post(
        "/standalone/integrity-check", response_model=IntegrityCheckResponse
    )
    async def standalone_integrity_check(body: StandaloneIntegrityCheckRequest):
        if not (body.paper_content or "").strip():
            raise HTTPException(status_code=400, detail="paper_content 不能为空")
        llm_judge = _resolve_llm()
        paper_keys: Optional[List[str]] = None
        if body.ground_with_passport and body.project_id:
            paper_keys = await passport_paper_keys(
                _artifact_store(), body.project_id
            )
        report = await run_all_modes(
            paper_content=body.paper_content,
            stage=body.stage,
            llm_judge=llm_judge,
            paper_keys=paper_keys,
        )
        return to_integrity_response(report)

    @router.post(
        "/standalone/citation-check",
        response_model=StandaloneCitationCheckResponse,
    )
    async def standalone_citation_check(body: StandaloneCitationCheckRequest):
        draft = body.draft or ""
        if not draft.strip():
            raise HTTPException(status_code=400, detail="draft 不能为空")
        try:
            normalize_citation_style(body.style)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        papers: List[Any] = []
        if body.project_id:
            papers, _ = await passport_corpus(_artifact_store(), body.project_id)
        result = check_draft_citations(draft, papers, body.style)
        return StandaloneCitationCheckResponse(
            checked=result.checked,
            style=result.style,
            paper_count=result.paper_count,
            citation_count=result.citation_count,
            cited_keys=list(result.cited_keys),
            unknown_keys=list(result.unknown_keys),
            uncited_keys=list(result.uncited_keys),
            references=list(result.references),
        )

    # 单环节 fact-check 端点拆到独立子路由模块（架构棘轮：本文件贴近 800 行上限），
    # 在 `/{project_id}` 路由之前挂载。
    router.include_router(
        create_standalone_fact_check_router(_resolve_llm, _artifact_store)
    )
    # 完整性人工裁定（override）子路由：POST /{project_id}/integrity-check/override。
    router.include_router(
        create_integrity_override_router(integrity_reports, _artifact_store)
    )
    # 规划大纲持久化端点（子路由；同样在 `/{project_id}` 之前挂载）。
    router.include_router(create_planning_outline_router(_outline_store))

    # 过程记录端点（子路由；同样在 `/{project_id}` 之前挂载）。
    async def _process_record_state(project_id: str) -> PipelineState:
        return await _require_state(_store(), project_id)

    async def _process_record_artifacts(project_id: str) -> List[Any]:
        return await _artifact_store().list(project_id)

    router.include_router(
        create_process_record_router(
            _process_record_state, _process_record_artifacts, _resolve_llm
        )
    )
    # 灵活性端点（jump / complete / entry-suggestion 子路由；同样在 `/{project_id}` 之前挂载）。
    router.include_router(
        create_pipeline_flex_router(
            _store,
            artifact_store_getter=_artifact_store,
            outline_store_getter=_outline_store,
            writing_statuses_lister=writing_statuses_lister
            or _default_writing_statuses_lister,
        )
    )

    @router.get("/{project_id}", response_model=PipelineStateDTO)
    async def get_state(project_id: str):
        state = await _require_state(_store(), project_id)
        return _to_state_response(state)

    @router.post(
        "/{project_id}/checkpoints/{checkpoint_id}/confirm",
        response_model=PipelineStateDTO,
    )
    async def confirm_checkpoint_endpoint(
        project_id: str,
        checkpoint_id: str,
        body: ConfirmCheckpointRequest,
    ):
        store_impl = _store()

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise _not_initialized_error(project_id)
            return confirm_stage_checkpoint(
                state,
                checkpoint_id,
                decision=body.decision,
                note=body.note,
            )

        try:
            updated = await store_impl.mutate(project_id, _apply)
        except CheckpointError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _to_state_response(updated)

    @router.post(
        "/{project_id}/checkpoints/{checkpoint_id}/skip",
        response_model=PipelineStateDTO,
    )
    async def skip_checkpoint_endpoint(
        project_id: str,
        checkpoint_id: str,
        body: SkipCheckpointRequest,
    ):
        store_impl = _store()

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise _not_initialized_error(project_id)
            return skip_stage_checkpoint(state, checkpoint_id, reason=body.reason)

        try:
            updated = await store_impl.mutate(project_id, _apply)
        except CheckpointError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _to_state_response(updated)

    @router.post("/{project_id}/advance", response_model=PipelineStateDTO)
    async def advance(project_id: str, body: AdvanceRequest):
        store_impl = _store()

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise _not_initialized_error(project_id)
            current_cp = find_current_checkpoint(state)
            decision = body.decision or (
                current_cp.user_decision if current_cp else None
            )
            target_stage = _resolve_target_stage(state, body, decision)
            return advance_pipeline(state, target_stage)

        try:
            updated = await store_impl.mutate(project_id, _apply)
        except (InvalidPipelineTransition, CheckpointError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _to_state_response(updated)

    @router.post("/{project_id}/reopen", response_model=PipelineStateDTO)
    async def reopen_endpoint(project_id: str, body: ReopenRequest):
        target = _parse_stage(body.target_stage)
        store_impl = _store()

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise _not_initialized_error(project_id)
            return reopen_stage(state, target, reason=body.reason)

        try:
            updated = await store_impl.mutate(project_id, _apply)
        except InvalidPipelineTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _to_state_response(updated)

    @router.post("/{project_id}/reset", response_model=PipelineStateDTO)
    async def reset_endpoint(project_id: str, body: ResetPipelineRequest):
        start_stage = (
            _parse_stage(body.start_stage) if body.start_stage else PipelineStage.IDEATION
        )
        raw_max = body.max_revision_rounds
        validated_max = (
            _parse_max_revision_rounds(raw_max) if raw_max is not None else None
        )
        store_impl = _store()

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise _not_initialized_error(project_id)
            # 缺省时沿用既有上限（不因 reset 丢失项目级配置）
            return init_pipeline(
                project_id=project_id,
                start_stage=start_stage,
                max_revision_rounds=(
                    validated_max
                    if validated_max is not None
                    else state.max_revision_rounds
                ),
                auto_advance=state.auto_advance,
            )

        updated = await store_impl.mutate(
            project_id, _apply, replace_checkpoints=True
        )
        return _to_state_response(updated)

    @router.post(
        "/{project_id}/integrity-check",
        response_model=IntegrityCheckResponse,
    )
    async def integrity_check(project_id: str, body: IntegrityCheckRequest):
        await _require_state(_store(), project_id)
        llm_judge = _resolve_llm()
        paper_keys: Optional[List[str]] = None
        if body.ground_with_passport:
            paper_keys = await passport_paper_keys(_artifact_store(), project_id)
        report = await run_all_modes(
            paper_content=body.paper_content,
            stage=body.stage,
            llm_judge=llm_judge,
            paper_keys=paper_keys,
        )
        await integrity_reports.save(report, project_id)
        await record_integrity_artifact(_artifact_store(), project_id, report)
        return to_integrity_response(report)

    @router.post("/{project_id}/artifacts", response_model=ArtifactDTO)
    async def record_artifact_endpoint(project_id: str, body: RecordArtifactRequest):
        await _require_state(_store(), project_id)
        try:
            stage = validate_stage_kind(body.stage, body.kind)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        record = await _artifact_store().record(
            project_id=project_id,
            stage=stage.value,
            kind=body.kind,
            path=(body.path or None),
            sha256=(body.sha256 or None),
            metadata=body.metadata or {},
        )
        return _artifact_dto(record)

    @router.get(
        "/{project_id}/artifacts", response_model=ArtifactListResponse
    )
    async def list_artifacts_endpoint(
        project_id: str, stage: Optional[str] = Query(None)
    ):
        await _require_state(_store(), project_id)
        stage_value: Optional[str] = None
        if stage is not None:
            try:
                stage_value = PipelineStage(stage).value
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail=f"未知流水线阶段: {stage}"
                ) from exc
        records = await _artifact_store().list(project_id, stage=stage_value)
        return ArtifactListResponse(artifacts=[_artifact_dto(r) for r in records])

    register_passport_endpoints(
        router,
        get_state_store=_store,
        get_artifact_store=_artifact_store,
        get_reset_store=_reset_store,
        passport_root=_passport_root,
    )

    return router


async def _require_state(
    store: PipelineStore,
    project_id: str,
) -> PipelineState:
    state = await store.get(project_id)
    if state is None:
        raise _not_initialized_error(project_id)
    return state


def _not_initialized_error(project_id: str) -> HTTPException:
    """未初始化流水线的统一 404（get / 事务内 read-modify-write 共用文案）。"""
    return HTTPException(status_code=404, detail=f"流水线未初始化: {project_id}")


def _parse_stage(raw: str) -> PipelineStage:
    try:
        return PipelineStage(raw)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"未知流水线阶段: {raw}"
        ) from exc


def _resolve_target_stage(
    state: PipelineState,
    body: AdvanceRequest,
    decision: Optional[str],
) -> PipelineStage:
    """显式 target 优先；否则调用 ``get_next_stage`` 基于 decision/integrity_passed 推断。"""
    if body.target_stage is not None:
        return _parse_stage(body.target_stage)
    try:
        return get_next_stage(
            state.current_stage,
            decision=decision,
            integrity_passed=body.integrity_passed,
        )
    except InvalidPipelineTransition as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _parse_max_revision_rounds(raw: Optional[int]) -> int:
    """None → 默认上限；越界 400（ReopenRequest/Init/Reset 共用）。"""
    if raw is None:
        return MAX_REVISION_ROUNDS
    if not (MIN_REVISION_ROUNDS <= raw <= MAX_REVISION_ROUNDS_CEILING):
        raise HTTPException(
            status_code=400,
            detail=(
                f"max_revision_rounds 必须在 {MIN_REVISION_ROUNDS}–"
                f"{MAX_REVISION_ROUNDS_CEILING} 之间"
            ),
        )
    return raw


def _artifact_dto(record: ArtifactRecord) -> ArtifactDTO:
    data = record.to_dict()
    return ArtifactDTO(
        id=data["id"],
        project_id=data["project_id"],
        stage=data["stage"],
        kind=data["kind"],
        path=data.get("path"),
        sha256=data.get("sha256"),
        metadata=data.get("metadata") or {},
        created_at=data["created_at"],
    )


__all__ = [
    "AdvanceRequest",
    "ArtifactDTO",
    "ArtifactListResponse",
    "ArtifactStore",
    "CheckpointDTO",
    "ConfirmCheckpointRequest",
    "GroundingDTO",
    "InitPipelineRequest",
    "IntegrityCheckRequest",
    "IntegrityCheckResponse",
    "ModeVerdictDTO",
    "PipelineStateDTO",
    "PipelineStore",
    "RecordArtifactRequest",
    "ReopenRequest",
    "ResetBoundaryStore",
    "ResetPipelineRequest",
    "SkipCheckpointRequest",
    "StateStore",
    "create_research_pipeline_router",
]
