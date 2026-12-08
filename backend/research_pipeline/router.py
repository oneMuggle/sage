"""科研流水线 REST API 路由。

端点：
- POST   /init                                      初始化流水线（幂等）
- GET    /{project_id}                              查询流水线状态
- POST   /{project_id}/checkpoints/{cp_id}/confirm  确认当前阶段 checkpoint
- POST   /{project_id}/checkpoints/{cp_id}/skip     跳过当前阶段 checkpoint（需理由）
- POST   /{project_id}/advance                      推进到下一阶段（要求当前阶段已决策）
- POST   /{project_id}/integrity-check              运行 7 模式失败清单检查

状态通过 store 持久化：默认内存 ``StateStore``；``main.py`` 注入 SQLite
仓储（``SqliteStateStore``），重启后状态不丢。
"""

from __future__ import annotations

import logging
import tempfile
import uuid
from datetime import datetime, timezone  # noqa: UP017 - Py3.8 win7 LTS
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

logger = logging.getLogger(__name__)

from .artifacts import (
    ArtifactRecord,
    ArtifactStore,
    MemoryArtifactStore,
    passport_paper_keys,
)
from .checkpoints import (
    CheckpointError,
    advance_pipeline,
    confirm_stage_checkpoint,
    find_current_checkpoint,
    init_pipeline,
    skip_stage_checkpoint,
)
from .handoff import validate_stage_kind
from .integrity_modes import (
    IntegrityModesReport,
    ModeCheckResult,
    run_all_modes,
)
from .models import (
    CheckpointRecord,
    CheckpointStatus,
    LLMCallable,
    PipelineStage,
    PipelineState,
    PipelineStatus,
)
from .passport import (
    PassportError,
    build_passport,
    build_pipeline_snapshot,
    load_passport,
    safe_project_segment,
    snapshot_digest,
    verify_artifacts,
    verify_snapshot_digest,
    write_passport,
)
from .passport_ledger import (
    KIND_BOUNDARY,
    LedgerError,
    awaiting_resume,
    find_boundary,
)
from .passport_store import MemoryResetBoundaryStore
from .pipeline_state_machine import (
    InvalidPipelineTransition,
    get_next_stage,
    next_sequential_stage,
)


class PipelineStore(Protocol):
    """流水线状态仓库协议（内存与 SQLite 实现同构）。"""

    async def save(self, state: PipelineState) -> PipelineState: ...

    async def get(self, project_id: str) -> Optional[PipelineState]: ...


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


class AdvanceRequest(BaseModel):
    target_stage: Optional[str] = None
    decision: Optional[str] = None
    integrity_passed: Optional[bool] = None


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


class GroundingDTO(BaseModel):
    checked: bool
    paper_count: int
    unknown_keys: List[str] = Field(default_factory=list)


class CheckpointDTO(BaseModel):
    id: str
    project_id: str
    stage: str
    status: str
    created_at: str
    confirmed_at: Optional[str] = None
    user_decision: Optional[str] = None
    revision_round: int = 0
    note: Optional[str] = None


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
    grounding: Optional[GroundingDTO] = None


class ExportPassportRequest(BaseModel):
    #: 导出目录（须为绝对路径）；缺省写入项目默认护照目录。
    export_dir: Optional[str] = None


class ExportPassportResponse(BaseModel):
    hash: str
    path: str
    stage: str
    next_stage: Optional[str] = None
    reset_tag: str
    generated_at: str
    artifact_count: int


class BoundaryEntryDTO(BaseModel):
    seq: int
    kind: str
    hash: Optional[str] = None
    consumes_hash: Optional[str] = None
    stage: Optional[str] = None
    next: Optional[str] = None
    generated_at: Optional[str] = None
    awaiting_resume: bool


class BoundaryListResponse(BaseModel):
    entries: List[BoundaryEntryDTO] = Field(default_factory=list)


class ResumePassportRequest(BaseModel):
    #: 按边界哈希定位护照（默认目录下 ``passport-<hash>.json``）。
    hash: Optional[str] = None
    #: 按文件路径定位护照（须为绝对路径）；与 ``hash`` 二选一。
    passport_path: Optional[str] = None
    #: 当前状态与护照快照不一致时，是否强制以快照覆盖。
    force: bool = False
    note: Optional[str] = None


class ArtifactVerificationDTO(BaseModel):
    status: str
    artifact_count: int = 0
    checked: int = 0
    unverified: List[str] = Field(default_factory=list)
    missing: List[str] = Field(default_factory=list)
    mismatched: List[str] = Field(default_factory=list)


class ResumePassportResponse(BaseModel):
    hash: str
    restored_stage: str
    previous_stage: Optional[str] = None
    ledger_seq: int
    verification: ArtifactVerificationDTO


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

    def _passport_dir(project_id: str) -> Path:
        return _passport_root() / safe_project_segment(project_id)

    def _resolve_export_dir(
        raw: Optional[str], project_id: str
    ) -> Path:
        if raw is None:
            return _passport_dir(project_id)
        directory = Path(raw).expanduser()
        if not directory.is_absolute():
            raise HTTPException(
                status_code=400, detail="export_dir 必须是绝对路径"
            )
        return directory

    def _resolve_resume_path(
        body: ResumePassportRequest, project_id: str
    ) -> Path:
        if body.passport_path is not None:
            path = Path(body.passport_path).expanduser()
            if not path.is_absolute():
                raise HTTPException(
                    status_code=400, detail="passport_path 必须是绝对路径"
                )
            return path
        assert body.hash is not None
        return _passport_dir(project_id) / (
            f"passport-{safe_project_segment(body.hash)}.json"
        )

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
        store_impl = _store()
        existing = await store_impl.get(body.project_id)
        if existing is not None:
            return _to_state_response(existing)
        start_stage = _parse_stage(body.start_stage) if body.start_stage else PipelineStage.IDEATION
        state = init_pipeline(project_id=body.project_id, start_stage=start_stage)
        await store_impl.save(state)
        return _to_state_response(state)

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
        state = await _require_state(store_impl, project_id)
        try:
            updated = confirm_stage_checkpoint(
                state,
                checkpoint_id,
                decision=body.decision,
                note=body.note,
            )
        except CheckpointError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await store_impl.save(updated)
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
        state = await _require_state(store_impl, project_id)
        try:
            updated = skip_stage_checkpoint(state, checkpoint_id, reason=body.reason)
        except CheckpointError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await store_impl.save(updated)
        return _to_state_response(updated)

    @router.post("/{project_id}/advance", response_model=PipelineStateDTO)
    async def advance(project_id: str, body: AdvanceRequest):
        store_impl = _store()
        state = await _require_state(store_impl, project_id)
        current_cp = find_current_checkpoint(state)
        decision = body.decision or (current_cp.user_decision if current_cp else None)
        try:
            target_stage = _resolve_target_stage(state, body, decision)
            updated = advance_pipeline(state, target_stage)
        except (InvalidPipelineTransition, CheckpointError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await store_impl.save(updated)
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
        return _to_integrity_response(report)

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

    @router.post(
        "/{project_id}/passport/export",
        response_model=ExportPassportResponse,
    )
    async def export_passport(project_id: str, body: ExportPassportRequest):
        state = await _require_state(_store(), project_id)
        artifacts = await _artifact_store().list(project_id)
        snapshot = build_pipeline_snapshot(state, artifacts)
        next_stage = next_sequential_stage(state.current_stage)
        next_value = next_stage.value if next_stage is not None else None
        target_dir = _resolve_export_dir(body.export_dir, project_id)
        generated_at = _now_iso()
        boundary_fields = {
            "project_id": project_id,
            "stage": state.current_stage.value,
            "next": next_value,
            "snapshot_digest": snapshot_digest(snapshot),
            "generated_at": generated_at,
            "session_marker": uuid.uuid4().hex,
        }
        try:
            entry, _seq = await _reset_store().append_boundary(
                project_id, boundary_fields
            )
        except LedgerError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        entries = await _reset_store().list_entries(project_id)
        passport = build_passport(
            snapshot=snapshot,
            ledger_entries=entries,
            generated_at=generated_at,
        )
        boundary_hash = str(entry["hash"])
        try:
            path = write_passport(passport, target_dir, boundary_hash)
        except OSError as exc:
            raise HTTPException(
                status_code=500, detail=f"护照写入失败: {exc}"
            ) from exc
        return ExportPassportResponse(
            hash=boundary_hash,
            path=str(path),
            stage=state.current_stage.value,
            next_stage=next_value,
            reset_tag=_reset_tag(
                boundary_hash, state.current_stage.value, next_value
            ),
            generated_at=generated_at,
            artifact_count=len(artifacts),
        )

    @router.get(
        "/{project_id}/passport/boundaries",
        response_model=BoundaryListResponse,
    )
    async def list_boundaries(project_id: str):
        await _require_state(_store(), project_id)
        entries = await _reset_store().list_entries(project_id)
        pending = set(awaiting_resume(entries))
        return BoundaryListResponse(
            entries=[
                _boundary_dto(index, entry, pending)
                for index, entry in enumerate(entries)
            ]
        )

    @router.post(
        "/{project_id}/passport/resume",
        response_model=ResumePassportResponse,
    )
    async def resume_passport(project_id: str, body: ResumePassportRequest):
        if (body.hash is None) == (body.passport_path is None):
            raise HTTPException(
                status_code=400,
                detail="hash 与 passport_path 必须且只能提供一个",
            )
        path = _resolve_resume_path(body, project_id)
        if not path.is_file():
            raise HTTPException(
                status_code=404, detail=f"护照文件不存在: {path}"
            )
        try:
            passport = load_passport(path)
        except PassportError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if passport["project_id"] != project_id:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"护照属于项目 {passport['project_id']}，"
                    f"与目标项目 {project_id} 不符"
                ),
            )
        target_hash = _resolve_boundary_hash(body.hash, passport)
        if target_hash is None:
            raise HTTPException(
                status_code=409, detail="护照中没有等待续接的边界"
            )
        boundary_entry = find_boundary(
            passport["reset_boundary"], target_hash
        )
        if boundary_entry is None:
            raise HTTPException(
                status_code=400,
                detail=f"护照账本中不存在边界 {target_hash}",
            )
        if not verify_snapshot_digest(passport, boundary_entry):
            raise HTTPException(
                status_code=400,
                detail="快照摘要与边界不一致，护照可能被篡改",
            )
        snapshot = passport["snapshot"]
        try:
            restored = _state_from_snapshot(snapshot)
        except (KeyError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail=f"快照状态无法恢复: {exc}"
            ) from exc
        current = await _store().get(project_id)
        if (
            current is not None
            and not _states_match(current, snapshot)
            and not body.force
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"当前状态（stage={current.current_stage.value}）与护照"
                    f"（stage={snapshot['current_stage']}）不一致；"
                    "传入 force=true 强制以护照快照覆盖"
                ),
            )
        resume_fields = {
            "project_id": project_id,
            "consumes_hash": target_hash,
            "stage": str(snapshot["current_stage"]),
            "generated_at": _now_iso(),
            "session_marker": uuid.uuid4().hex,
            "user_note": body.note,
        }
        try:
            _entry, seq = await _reset_store().consume(
                project_id,
                passport["reset_boundary"],
                target_hash,
                resume_fields,
            )
        except LedgerError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await _store().save(restored)
        return ResumePassportResponse(
            hash=target_hash,
            restored_stage=str(snapshot["current_stage"]),
            previous_stage=(
                current.current_stage.value if current is not None else None
            ),
            ledger_seq=seq,
            verification=_verification_dto(verify_artifacts(snapshot)),
        )

    return router


async def _require_state(
    store: PipelineStore,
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
        note=data.get("note"),
    )


def _to_integrity_response(report: IntegrityModesReport) -> IntegrityCheckResponse:
    grounding: Optional[GroundingDTO] = None
    if report.grounding:
        grounding = GroundingDTO(
            checked=bool(report.grounding.get("checked")),
            paper_count=int(report.grounding.get("paper_count") or 0),
            unknown_keys=[str(key) for key in report.grounding.get("unknown_keys") or []],
        )
    return IntegrityCheckResponse(
        passed=report.passed,
        has_suspected=report.has_suspected,
        failure_count=len(report.failures),
        suspected_count=len(report.suspected),
        results=[_mode_verdict_dto(r) for r in report.results],
        grounding=grounding,
    )


def _mode_verdict_dto(result: ModeCheckResult) -> ModeVerdictDTO:
    data = result.to_dict()
    return ModeVerdictDTO(
        mode=data["mode"],
        verdict=data["verdict"],
        reasoning=data["reasoning"],
        checked_at=data["checked_at"],
    )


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


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()  # noqa: UP017


def _reset_tag(
    boundary_hash: str, stage: str, next_stage: Optional[str]
) -> str:
    return (
        f"[PASSPORT-RESET: hash={boundary_hash}, stage={stage}, "
        f"next={next_stage}]"
    )


def _resolve_boundary_hash(
    requested: Optional[str], passport: Mapping[str, Any]
) -> Optional[str]:
    if requested is not None:
        return requested
    pending = awaiting_resume(passport["reset_boundary"])
    return pending[-1] if pending else None


def _boundary_dto(
    index: int, entry: Mapping[str, Any], pending: set
) -> BoundaryEntryDTO:
    boundary_hash = entry.get("hash")
    return BoundaryEntryDTO(
        seq=index,
        kind=str(entry.get("kind")),
        hash=boundary_hash,
        consumes_hash=entry.get("consumes_hash"),
        stage=entry.get("stage"),
        next=entry.get("next"),
        generated_at=entry.get("generated_at"),
        awaiting_resume=(
            entry.get("kind") == KIND_BOUNDARY
            and boundary_hash in pending
        ),
    )


def _parse_ts(raw: Optional[str]):
    if raw is None:
        return None
    return datetime.fromisoformat(raw)


def _state_from_snapshot(snapshot: Mapping[str, Any]) -> PipelineState:
    """由护照快照重建 ``PipelineState``（与 ``to_dict`` 互逆）。"""
    checkpoints = tuple(
        CheckpointRecord(
            id=raw["id"],
            project_id=raw["project_id"],
            stage=PipelineStage(raw["stage"]),
            status=CheckpointStatus(raw["status"]),
            created_at=_parse_ts(raw["created_at"]),
            confirmed_at=_parse_ts(raw.get("confirmed_at")),
            user_decision=raw.get("user_decision"),
            revision_round=int(raw.get("revision_round") or 0),
            note=raw.get("note"),
        )
        for raw in snapshot.get("checkpoints") or []
    )
    return PipelineState(
        project_id=str(snapshot["project_id"]),
        current_stage=PipelineStage(snapshot["current_stage"]),
        status=PipelineStatus(snapshot["status"]),
        revision_round=int(snapshot["revision_round"]),
        checkpoints=checkpoints,
        created_at=_parse_ts(snapshot["created_at"]),
        updated_at=_parse_ts(snapshot["updated_at"]),
    )


def _states_match(
    state: PipelineState, snapshot: Mapping[str, Any]
) -> bool:
    """状态与快照是否等价（续接 force 守卫用）。"""
    data = state.to_dict()
    if data["current_stage"] != snapshot.get("current_stage"):
        return False
    if data["status"] != snapshot.get("status"):
        return False
    if data["revision_round"] != snapshot.get("revision_round"):
        return False
    current_checkpoints = [
        (cp["id"], cp["status"]) for cp in data["checkpoints"]
    ]
    snapshot_checkpoints = [
        (cp.get("id"), cp.get("status"))
        for cp in snapshot.get("checkpoints") or []
    ]
    return current_checkpoints == snapshot_checkpoints


def _verification_dto(result: Mapping[str, Any]) -> ArtifactVerificationDTO:
    return ArtifactVerificationDTO(
        status=str(result.get("status")),
        artifact_count=int(result.get("artifact_count") or 0),
        checked=int(result.get("checked") or 0),
        unverified=[str(item) for item in result.get("unverified") or []],
        missing=[str(item) for item in result.get("missing") or []],
        mismatched=[str(item) for item in result.get("mismatched") or []],
    )


__all__ = [
    "AdvanceRequest",
    "ArtifactDTO",
    "ArtifactListResponse",
    "ArtifactStore",
    "ArtifactVerificationDTO",
    "BoundaryEntryDTO",
    "BoundaryListResponse",
    "CheckpointDTO",
    "ConfirmCheckpointRequest",
    "ExportPassportRequest",
    "ExportPassportResponse",
    "GroundingDTO",
    "InitPipelineRequest",
    "IntegrityCheckRequest",
    "IntegrityCheckResponse",
    "ModeVerdictDTO",
    "PipelineStateDTO",
    "PipelineStore",
    "RecordArtifactRequest",
    "ResetBoundaryStore",
    "ResumePassportRequest",
    "ResumePassportResponse",
    "SkipCheckpointRequest",
    "StateStore",
    "create_research_pipeline_router",
]
