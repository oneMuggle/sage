"""科研流水线 checkpoint 管理。

每阶段结束创建 PENDING checkpoint，用户确认后改为 CONFIRMED，方可推进到下一阶段。
支持查询项目的所有 checkpoint 历史、获取最新 checkpoint、以及检查某阶段是否已确认。

设计参考：ARS 的 FULL/SLIM/MANDATORY 三级 checkpoint 简化为二元（PENDING/CONFIRMED），
由调用方决定哪些阶段需要强制确认。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Optional

from .models import (
    CheckpointRecord,
    CheckpointStatus,
    PipelineStage,
    PipelineState,
    PipelineStatus,
    make_checkpoint_id,
)
from .pipeline_state_machine import validate_transition


class CheckpointError(Exception):  # noqa: N818
    """checkpoint 操作失败时抛出。"""


def create_checkpoint(
    project_id: str,
    stage: PipelineStage,
    revision_round: int = 0,
) -> CheckpointRecord:
    """创建 PENDING checkpoint（阶段完成时调用）。"""
    now = datetime.now(timezone.utc)  # noqa: UP017
    return CheckpointRecord(
        id=make_checkpoint_id(project_id, stage),
        project_id=project_id,
        stage=stage,
        status=CheckpointStatus.PENDING,
        created_at=now,
        confirmed_at=None,
        user_decision=None,
        revision_round=revision_round,
    )


def confirm_checkpoint(
    checkpoint: CheckpointRecord,
    user_decision: Optional[str] = None,
) -> CheckpointRecord:
    """将 PENDING checkpoint 标记为 CONFIRMED。

    Parameters
    ----------
    checkpoint
        待确认的 checkpoint（必须为 PENDING 状态）。
    user_decision
        用户在该 checkpoint 的决策（如 REVIEW 阶段的 accept/minor/major/reject）。
    """
    if checkpoint.status != CheckpointStatus.PENDING:
        raise CheckpointError(
            f"checkpoint {checkpoint.id} 状态为 {checkpoint.status.value}，不可确认"
        )
    now = datetime.now(timezone.utc)  # noqa: UP017
    return replace(
        checkpoint,
        status=CheckpointStatus.CONFIRMED,
        confirmed_at=now,
        user_decision=user_decision,
    )


def skip_checkpoint(checkpoint: CheckpointRecord) -> CheckpointRecord:
    """将 PENDING checkpoint 标记为 SKIPPED（用于不需要确认的可选阶段）。"""
    if checkpoint.status != CheckpointStatus.PENDING:
        raise CheckpointError(
            f"checkpoint {checkpoint.id} 状态为 {checkpoint.status.value}，不可跳过"
        )
    now = datetime.now(timezone.utc)  # noqa: UP017
    return replace(
        checkpoint,
        status=CheckpointStatus.SKIPPED,
        confirmed_at=now,
    )


def advance_pipeline(
    state: PipelineState,
    target_stage: PipelineStage,
    user_decision: Optional[str] = None,
) -> PipelineState:
    """推进流水线到 target_stage：确认当前 checkpoint + 创建新 checkpoint。

    流程：
    1. 找到当前阶段的 PENDING checkpoint 并确认
    2. 验证转换合法性
    3. 创建 target_stage 的 PENDING checkpoint
    4. 返回新的 PipelineState

    Parameters
    ----------
    state
        当前流水线状态。
    target_stage
        目标阶段。
    user_decision
        当前阶段的用户决策（如 REVIEW 的 accept/minor/major）。
    """
    pending = _find_pending_checkpoint(state, state.current_stage)
    confirmed_cp = confirm_checkpoint(pending, user_decision)

    validate_transition(
        state.current_stage,
        target_stage,
        revision_round=state.revision_round,
    )

    new_revision_round = state.revision_round
    if target_stage == PipelineStage.REVISION:
        new_revision_round = state.revision_round + 1

    new_checkpoints = tuple(
        confirmed_cp if cp.id == pending.id else cp
        for cp in state.checkpoints
    )

    new_cp = create_checkpoint(
        state.project_id,
        target_stage,
        revision_round=new_revision_round,
    )

    now = datetime.now(timezone.utc)  # noqa: UP017
    new_status = (
        PipelineStatus.COMPLETED
        if target_stage == PipelineStage.FINALIZE
        else PipelineStatus.ACTIVE
    )

    return PipelineState(
        project_id=state.project_id,
        current_stage=target_stage,
        status=new_status,
        revision_round=new_revision_round,
        checkpoints=new_checkpoints + (new_cp,),
        created_at=state.created_at,
        updated_at=now,
    )


def init_pipeline(
    project_id: str,
    start_stage: PipelineStage = PipelineStage.IDEATION,
) -> PipelineState:
    """初始化流水线状态（创建第一个 checkpoint）。"""
    now = datetime.now(timezone.utc)  # noqa: UP017
    first_cp = create_checkpoint(project_id, start_stage)
    return PipelineState(
        project_id=project_id,
        current_stage=start_stage,
        status=PipelineStatus.ACTIVE,
        revision_round=0,
        checkpoints=(first_cp,),
        created_at=now,
        updated_at=now,
    )


def get_latest_checkpoint(state: PipelineState) -> Optional[CheckpointRecord]:
    """获取最新的 checkpoint（按 created_at 排序）。"""
    if not state.checkpoints:
        return None
    return max(state.checkpoints, key=lambda cp: cp.created_at)


def is_stage_confirmed(state: PipelineState, stage: PipelineStage) -> bool:
    """检查某阶段是否已有 CONFIRMED checkpoint。"""
    return any(
        cp.stage == stage and cp.status == CheckpointStatus.CONFIRMED
        for cp in state.checkpoints
    )


def _find_pending_checkpoint(
    state: PipelineState, stage: PipelineStage
) -> CheckpointRecord:
    """找到指定阶段的 PENDING checkpoint。"""
    for cp in state.checkpoints:
        if cp.stage == stage and cp.status == CheckpointStatus.PENDING:
            return cp
    raise CheckpointError(f"阶段 {stage.value} 无 PENDING checkpoint")


__all__ = [
    "CheckpointError",
    "advance_pipeline",
    "confirm_checkpoint",
    "create_checkpoint",
    "get_latest_checkpoint",
    "init_pipeline",
    "is_stage_confirmed",
    "skip_checkpoint",
]
