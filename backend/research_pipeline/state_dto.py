"""流水线状态 DTO 与序列化助手。

从 ``router.py`` 抽出（架构棘轮：主 router 贴近 800 行上限），供
``flex_router.py`` 等子路由复用，避免子路由反向 import 主路由。
"""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field

from .models import CheckpointRecord, PipelineState
from .pipeline_state_machine import (
    MAX_REVISION_ROUNDS,
    InvalidPipelineTransition,
    get_next_stage,
)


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
    max_revision_rounds: int = MAX_REVISION_ROUNDS
    auto_advance: bool = False
    auto_advance_streak: int = 0
    checkpoints: List[CheckpointDTO] = Field(default_factory=list)
    created_at: str
    updated_at: str
    next_stage_hint: Optional[str] = None


def checkpoint_dto(cp) -> CheckpointDTO:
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


def to_state_response(state: PipelineState) -> PipelineStateDTO:
    """``PipelineState`` → ``PipelineStateDTO``（含 ``next_stage_hint`` 推断）。"""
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
        max_revision_rounds=data.get("max_revision_rounds", MAX_REVISION_ROUNDS),
        auto_advance=bool(data.get("auto_advance", False)),
        auto_advance_streak=int(data.get("auto_advance_streak", 0)),
        checkpoints=[checkpoint_dto(cp) for cp in data["checkpoints"]],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
        next_stage_hint=next_stage_hint,
    )


__all__ = [
    "CheckpointDTO",
    "PipelineStateDTO",
    "checkpoint_dto",
    "to_state_response",
]
