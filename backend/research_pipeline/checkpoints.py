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
from .pipeline_state_machine import (
    MAX_REVISION_ROUNDS,
    MAX_REVISION_ROUNDS_CEILING,
    MIN_REVISION_ROUNDS,
    InvalidPipelineTransition,
    validate_transition,
)

#: 强制确认阶段：不允许跳过，必须显式确认（诚信门与评审决定）。
MANDATORY_STAGES = frozenset(
    {
        PipelineStage.PRE_INTEGRITY,
        PipelineStage.REVIEW,
        PipelineStage.POST_INTEGRITY,
    }
)

#: 向前跳转时中间跳过阶段的默认备注。
DEFAULT_JUMP_NOTE = "向前跳转跳过"

#: 信任模式（auto_advance）连续自动确认上限：达此后下一次需显式确认（ARS awareness guard）。
AUTO_ADVANCE_AWARENESS_GUARD = 4

#: 信任模式下跳过阶段且未填理由时的默认备注。
TRUST_MODE_SKIP_NOTE = "信任模式跳过"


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
    """确认当前阶段的 checkpoint，记录用户决策与备注，返回新状态。

    显式确认会清零信任模式连续自动计数（awareness guard 重新计数）。
    """
    cp = _find_checkpoint(state, checkpoint_id)
    if cp.stage != state.current_stage:
        raise CheckpointError(
            f"checkpoint {cp.id} 属于阶段 {cp.stage.value}，"
            f"当前阶段为 {state.current_stage.value}，不可确认"
        )
    confirmed = confirm_checkpoint(cp, user_decision=decision)
    if note is not None:
        confirmed = replace(confirmed, note=note)
    new_state = _replace_checkpoint(state, confirmed)
    if state.auto_advance_streak:
        new_state = replace(new_state, auto_advance_streak=0)
    return new_state


def skip_stage_checkpoint(
    state: PipelineState,
    checkpoint_id: str,
    reason: str,
) -> PipelineState:
    """跳过当前阶段的 checkpoint（必须填写理由；信任模式下可留空）。

    强制阶段不可跳过；显式跳过会清零信任模式连续自动计数。
    """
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
        if not state.auto_advance:
            raise CheckpointError("跳过阶段必须填写理由")
        stripped = TRUST_MODE_SKIP_NOTE
    skipped = skip_checkpoint(cp)
    skipped = replace(skipped, note=stripped)
    new_state = _replace_checkpoint(state, skipped)
    if state.auto_advance_streak:
        new_state = replace(new_state, auto_advance_streak=0)
    return new_state


def advance_pipeline(
    state: PipelineState,
    target_stage: PipelineStage,
) -> PipelineState:
    """推进流水线到 target_stage。

    流程：
    1. 要求当前阶段 checkpoint 已 CONFIRMED/SKIPPED；信任模式（auto_advance）下
       非强制阶段的 PENDING checkpoint 自动确认（user_decision="auto"），
       连续自动达 ``AUTO_ADVANCE_AWARENESS_GUARD`` 次后插回一次显式确认
    2. 验证转换合法性
    3. 创建 target_stage 的 PENDING checkpoint
    4. 返回新的 PipelineState
    """
    current_cp = find_current_checkpoint(state)
    if current_cp is None:
        raise CheckpointError(
            f"阶段 {state.current_stage.value} 无 checkpoint，无法推进"
        )
    auto_confirmed = False
    if current_cp.status == CheckpointStatus.PENDING:
        non_mandatory = state.current_stage not in MANDATORY_STAGES
        if (
            state.auto_advance
            and non_mandatory
            and state.auto_advance_streak < AUTO_ADVANCE_AWARENESS_GUARD
        ):
            now_cp = datetime.now(timezone.utc)  # noqa: UP017
            auto_cp = replace(
                current_cp,
                status=CheckpointStatus.CONFIRMED,
                confirmed_at=now_cp,
                user_decision=current_cp.user_decision or "auto",
            )
            state = _replace_checkpoint(state, auto_cp)
            auto_confirmed = True
        elif (
            state.auto_advance
            and non_mandatory
            and state.auto_advance_streak >= AUTO_ADVANCE_AWARENESS_GUARD
        ):
            raise CheckpointError(
                f"连续自动推进已达 {AUTO_ADVANCE_AWARENESS_GUARD} 次，"
                f"请再次显式确认阶段 {state.current_stage.value}"
            )
        else:
            raise CheckpointError(
                f"阶段 {state.current_stage.value} 尚未确认"
                f"（checkpoint {current_cp.id} 仍为 pending），请先确认或跳过"
            )

    validate_transition(
        state.current_stage,
        target_stage,
        revision_round=state.revision_round,
        max_revision_rounds=state.max_revision_rounds,
    )

    new_revision_round = state.revision_round
    if target_stage == PipelineStage.REVISION:
        new_revision_round = state.revision_round + 1

    new_streak = state.auto_advance_streak + (1 if auto_confirmed else 0)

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
        max_revision_rounds=state.max_revision_rounds,
        auto_advance=state.auto_advance,
        auto_advance_streak=new_streak,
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
        max_revision_rounds=state.max_revision_rounds,
        auto_advance=state.auto_advance,
        auto_advance_streak=0,
        created_at=state.created_at,
        updated_at=now,
    )


def jump_to_stage(
    state: PipelineState,
    target_stage: PipelineStage,
    reason: Optional[str] = None,
) -> PipelineState:
    """向前跳转（换入口继续）：中间非强制阶段自动记为已跳过。

    落点钳制（对齐 ARS「mid-entry cannot skip」）：current 与 target 之间
    （不含两端）出现强制阶段时，落点为最早的强制阶段。
    当前阶段为强制阶段且其 checkpoint 仍 PENDING → CheckpointError（先确认）；
    非强制 PENDING → 记为 SKIPPED（note=reason 或缺省文案）。
    回退请使用 :func:`reopen_stage`。
    """
    order = PIPELINE_STAGE_ORDER
    cur_idx = order.index(state.current_stage)
    tgt_idx = order.index(target_stage)
    if tgt_idx <= cur_idx:
        raise InvalidPipelineTransition(
            f"只能向前跳转（当前 {state.current_stage.value}，目标 {target_stage.value}）；"
            "回退请使用 reopen"
        )
    landing_idx = tgt_idx
    for idx in range(cur_idx + 1, tgt_idx):
        if order[idx] in MANDATORY_STAGES:
            landing_idx = idx
            break
    landing = order[landing_idx]
    note = (reason or "").strip() or DEFAULT_JUMP_NOTE
    now = datetime.now(timezone.utc)  # noqa: UP017

    checkpoints = list(state.checkpoints)
    current_cp = find_current_checkpoint(state)
    if current_cp is not None and current_cp.status == CheckpointStatus.PENDING:
        if state.current_stage in MANDATORY_STAGES:
            raise CheckpointError(
                f"当前强制阶段 {state.current_stage.value} 尚未确认，不能向前跳转"
            )
        checkpoints = [
            replace(cp, status=CheckpointStatus.SKIPPED, confirmed_at=now, note=note)
            if cp.id == current_cp.id
            else cp
            for cp in checkpoints
        ]
    for idx in range(cur_idx + 1, landing_idx):
        skipped_cp = create_checkpoint(
            state.project_id, order[idx], revision_round=state.revision_round
        )
        skipped_cp = replace(
            skipped_cp, status=CheckpointStatus.SKIPPED, confirmed_at=now, note=note
        )
        checkpoints.append(skipped_cp)

    new_revision_round = state.revision_round
    if landing == PipelineStage.REVISION:
        new_revision_round = state.revision_round + 1
    landing_cp = create_checkpoint(
        state.project_id, landing, revision_round=new_revision_round
    )
    checkpoints.append(landing_cp)
    # 与 advance_pipeline 一致：落到 FINALIZE 即终态 completed
    new_status = (
        PipelineStatus.COMPLETED
        if landing == PipelineStage.FINALIZE
        else PipelineStatus.ACTIVE
    )
    return PipelineState(
        project_id=state.project_id,
        current_stage=landing,
        status=new_status,
        revision_round=new_revision_round,
        checkpoints=tuple(checkpoints),
        max_revision_rounds=state.max_revision_rounds,
        auto_advance=state.auto_advance,
        auto_advance_streak=0,
        created_at=state.created_at,
        updated_at=now,
    )


def complete_pipeline(state: PipelineState) -> PipelineState:
    """阶段性收尾：任意阶段直接置 COMPLETED（幂等；reopen 可重新激活）。"""
    if state.status == PipelineStatus.COMPLETED:
        return state
    now = datetime.now(timezone.utc)  # noqa: UP017
    return replace(state, status=PipelineStatus.COMPLETED, updated_at=now)


def init_pipeline(
    project_id: str,
    start_stage: PipelineStage = PipelineStage.IDEATION,
    max_revision_rounds: int = MAX_REVISION_ROUNDS,
    auto_advance: bool = False,
) -> PipelineState:
    """初始化流水线状态（创建第一个 checkpoint）。"""
    if not (
        MIN_REVISION_ROUNDS <= max_revision_rounds <= MAX_REVISION_ROUNDS_CEILING
    ):
        raise ValueError(
            f"max_revision_rounds 必须在 {MIN_REVISION_ROUNDS}–"
            f"{MAX_REVISION_ROUNDS_CEILING} 之间"
        )
    now = datetime.now(timezone.utc)  # noqa: UP017
    first_cp = create_checkpoint(project_id, start_stage)
    return PipelineState(
        project_id=project_id,
        current_stage=start_stage,
        status=PipelineStatus.ACTIVE,
        revision_round=0,
        checkpoints=(first_cp,),
        max_revision_rounds=max_revision_rounds,
        auto_advance=auto_advance,
        auto_advance_streak=0,
        created_at=now,
        updated_at=now,
    )


def set_auto_advance(state: PipelineState, enabled: bool) -> PipelineState:
    """开关信任模式（自动推进）；变更时清零连续自动计数。"""
    if state.auto_advance == enabled:
        return state
    now = datetime.now(timezone.utc)  # noqa: UP017
    return replace(
        state,
        auto_advance=enabled,
        auto_advance_streak=0,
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
    "AUTO_ADVANCE_AWARENESS_GUARD",
    "DEFAULT_JUMP_NOTE",
    "MANDATORY_STAGES",
    "TRUST_MODE_SKIP_NOTE",
    "CheckpointError",
    "advance_pipeline",
    "complete_pipeline",
    "confirm_checkpoint",
    "confirm_stage_checkpoint",
    "create_checkpoint",
    "find_current_checkpoint",
    "get_latest_checkpoint",
    "init_pipeline",
    "is_stage_confirmed",
    "jump_to_stage",
    "reopen_stage",
    "set_auto_advance",
    "skip_checkpoint",
    "skip_stage_checkpoint",
]
