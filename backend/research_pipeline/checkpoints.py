"""科研流水线 checkpoint 管理（显式确认语义）。

每阶段结束时创建 PENDING checkpoint；用户通过 confirm / skip 明确决策后方可推进。
MANDATORY 阶段（完整性检查与审稿）不可跳过；其余阶段跳过必须填写理由。
推进（advance）不再自动确认 checkpoint —— 未决策时抛 ``CheckpointError``。

设计参考：ARS 的 FULL/SLIM/MANDATORY 三级 checkpoint 简化为两态确认 +
强制阶段集合（``MANDATORY_STAGES``）。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Optional

from .models import (
    PIPELINE_STAGE_ORDER,
    CheckpointRecord,
    CheckpointStatus,
    PipelineStage,
    PipelineState,
    PipelineStatus,
    make_checkpoint_id,
)
from .pipeline_state_machine import InvalidPipelineTransition, validate_transition

#: 强制确认阶段：不允许跳过，必须显式确认（诚信门与评审决定）。
MANDATORY_STAGES = frozenset(
    {
        PipelineStage.PRE_INTEGRITY,
        PipelineStage.REVIEW,
        PipelineStage.POST_INTEGRITY,
    }
)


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
    """将 PENDING checkpoint 标记为 SKIPPED（仅用于非强制阶段）。"""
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


def find_current_checkpoint(state: PipelineState) -> Optional[CheckpointRecord]:
    """返回当前阶段最新的 checkpoint（可能为 PENDING/CONFIRMED/SKIPPED）。"""
    candidates = [cp for cp in state.checkpoints if cp.stage == state.current_stage]
    if not candidates:
        return None
    return max(candidates, key=lambda cp: cp.created_at)


def confirm_stage_checkpoint(
    state: PipelineState,
    checkpoint_id: str,
    decision: Optional[str] = None,
    note: Optional[str] = None,
) -> PipelineState:
    """确认当前阶段的 checkpoint，记录用户决策与备注，返回新状态。"""
    cp = _find_checkpoint(state, checkpoint_id)
    if cp.stage != state.current_stage:
        raise CheckpointError(
            f"checkpoint {cp.id} 属于阶段 {cp.stage.value}，"
            f"当前阶段为 {state.current_stage.value}，不可确认"
        )
    confirmed = confirm_checkpoint(cp, user_decision=decision)
    if note is not None:
        confirmed = replace(confirmed, note=note)
    return _replace_checkpoint(state, confirmed)


def skip_stage_checkpoint(
    state: PipelineState,
    checkpoint_id: str,
    reason: str,
) -> PipelineState:
    """跳过当前阶段的 checkpoint（必须填写理由，强制阶段不可跳过）。"""
    cp = _find_checkpoint(state, checkpoint_id)
    if cp.stage != state.current_stage:
        raise CheckpointError(
            f"checkpoint {cp.id} 属于阶段 {cp.stage.value}，"
            f"当前阶段为 {state.current_stage.value}，不可跳过"
        )
    if cp.stage in MANDATORY_STAGES:
        raise CheckpointError(
            f"阶段 {cp.stage.value} 为强制确认阶段，不可跳过"
        )
    stripped = reason.strip() if reason else ""
    if not stripped:
        raise CheckpointError("跳过阶段必须填写理由")
    skipped = skip_checkpoint(cp)
    skipped = replace(skipped, note=stripped)
    return _replace_checkpoint(state, skipped)


def advance_pipeline(
    state: PipelineState,
    target_stage: PipelineStage,
) -> PipelineState:
    """推进流水线到 target_stage。

    流程：
    1. 要求当前阶段 checkpoint 已 CONFIRMED/SKIPPED（未决策 → CheckpointError）
    2. 验证转换合法性
    3. 创建 target_stage 的 PENDING checkpoint
    4. 返回新的 PipelineState
    """
    current_cp = find_current_checkpoint(state)
    if current_cp is None:
        raise CheckpointError(
            f"阶段 {state.current_stage.value} 无 checkpoint，无法推进"
        )
    if current_cp.status == CheckpointStatus.PENDING:
        raise CheckpointError(
            f"阶段 {state.current_stage.value} 尚未确认"
            f"（checkpoint {current_cp.id} 仍为 pending），请先确认或跳过"
        )

    validate_transition(
        state.current_stage,
        target_stage,
        revision_round=state.revision_round,
    )

    new_revision_round = state.revision_round
    if target_stage == PipelineStage.REVISION:
        new_revision_round = state.revision_round + 1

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
        checkpoints=state.checkpoints + (new_cp,),
        created_at=state.created_at,
        updated_at=now,
    )


def reopen_stage(
    state: PipelineState,
    target_stage: PipelineStage,
    reason: Optional[str] = None,
) -> PipelineState:
    """回到已到达的某阶段重做（向后或原地；禁止向前跳越）。

    追加一条新的 PENDING checkpoint（历史 checkpoint 保留）；终态 completed
    也会被重新激活为 ACTIVE。
    """
    order = PIPELINE_STAGE_ORDER
    if order.index(target_stage) > order.index(state.current_stage):
        raise InvalidPipelineTransition(
            f"不能向前跳转到 {target_stage.value}（只能回退到已到达的阶段）"
        )
    new_cp = create_checkpoint(
        state.project_id, target_stage, revision_round=state.revision_round
    )
    stripped = (reason or "").strip()
    if stripped:
        new_cp = replace(new_cp, note=stripped)
    now = datetime.now(timezone.utc)  # noqa: UP017
    return PipelineState(
        project_id=state.project_id,
        current_stage=target_stage,
        status=PipelineStatus.ACTIVE,
        revision_round=state.revision_round,
        checkpoints=state.checkpoints + (new_cp,),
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


def _find_checkpoint(state: PipelineState, checkpoint_id: str) -> CheckpointRecord:
    for cp in state.checkpoints:
        if cp.id == checkpoint_id:
            return cp
    raise CheckpointError(f"checkpoint 不存在: {checkpoint_id}")


def _replace_checkpoint(
    state: PipelineState, updated: CheckpointRecord
) -> PipelineState:
    if not any(cp.id == updated.id for cp in state.checkpoints):
        raise CheckpointError(f"checkpoint 不存在: {updated.id}")
    now = datetime.now(timezone.utc)  # noqa: UP017
    return replace(
        state,
        checkpoints=tuple(
            updated if cp.id == updated.id else cp for cp in state.checkpoints
        ),
        updated_at=now,
    )


__all__ = [
    "MANDATORY_STAGES",
    "CheckpointError",
    "advance_pipeline",
    "confirm_checkpoint",
    "confirm_stage_checkpoint",
    "create_checkpoint",
    "find_current_checkpoint",
    "get_latest_checkpoint",
    "init_pipeline",
    "is_stage_confirmed",
    "reopen_stage",
    "skip_checkpoint",
    "skip_stage_checkpoint",
]
