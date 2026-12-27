"""科研流水线护照端点（导出 / 账本列表 / 断点续接）。

从 ``router.py`` 拆出（architecture 行数守卫）：端点在
``create_research_pipeline_router`` 构造期通过 ``register_passport_endpoints``
注册到同一 ``APIRouter`` 上，对外路径不变：
``/api/v1/research-pipeline/{project_id}/passport/*``。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone  # noqa: UP017 - Py3.8 win7 LTS
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    List,
    Mapping,
    Optional,
)

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .artifacts import ArtifactStore
from .models import (
    CheckpointRecord,
    CheckpointStatus,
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
from .pipeline_state_machine import next_sequential_stage

if TYPE_CHECKING:
    from .router import PipelineStore, ResetBoundaryStore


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


def register_passport_endpoints(
    router: APIRouter,
    *,
    get_state_store: Callable[[], PipelineStore],
    get_artifact_store: Callable[[], ArtifactStore],
    get_reset_store: Callable[[], ResetBoundaryStore],
    passport_root: Callable[[], Path],
) -> None:
    """把护照三端点注册到给定 router（路径与前缀保持不变）。"""

    def _passport_dir(project_id: str) -> Path:
        return passport_root() / safe_project_segment(project_id)

    def _resolve_export_dir(raw: Optional[str], project_id: str) -> Path:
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

    async def _require_state(project_id: str) -> PipelineState:
        state = await get_state_store().get(project_id)
        if state is None:
            raise HTTPException(
                status_code=404, detail=f"流水线未初始化: {project_id}"
            )
        return state

    @router.post(
        "/{project_id}/passport/export",
        response_model=ExportPassportResponse,
    )
    async def export_passport(project_id: str, body: ExportPassportRequest):
        state = await _require_state(project_id)
        artifacts = await get_artifact_store().list(project_id)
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
            entry, _seq = await get_reset_store().append_boundary(
                project_id, boundary_fields
            )
        except LedgerError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        entries = await get_reset_store().list_entries(project_id)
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
        await _require_state(project_id)
        entries = await get_reset_store().list_entries(project_id)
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
        current = await get_state_store().get(project_id)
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
            _entry, seq = await get_reset_store().consume(
                project_id,
                passport["reset_boundary"],
                target_hash,
                resume_fields,
            )
        except LedgerError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await get_state_store().save(restored)
        return ResumePassportResponse(
            hash=target_hash,
            restored_stage=str(snapshot["current_stage"]),
            previous_stage=(
                current.current_stage.value if current is not None else None
            ),
            ledger_seq=seq,
            verification=_verification_dto(verify_artifacts(snapshot)),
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


def _parse_ts(raw: Optional[str]) -> Optional[datetime]:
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
        max_revision_rounds=int(snapshot.get("max_revision_rounds") or 2),
        auto_advance=bool(snapshot.get("auto_advance", False)),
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
    if data["max_revision_rounds"] != int(
        snapshot.get("max_revision_rounds") or 2
    ):
        return False
    if bool(data["auto_advance"]) != bool(snapshot.get("auto_advance", False)):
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
    "ArtifactVerificationDTO",
    "BoundaryEntryDTO",
    "BoundaryListResponse",
    "ExportPassportRequest",
    "ExportPassportResponse",
    "ResumePassportRequest",
    "ResumePassportResponse",
    "register_passport_endpoints",
]
