"""checkpoint 确认机制单元测试。"""

from dataclasses import replace

import pytest

from backend.research_pipeline.checkpoints import (
    CheckpointError,
    advance_pipeline,
    confirm_checkpoint,
    create_checkpoint,
    get_latest_checkpoint,
    init_pipeline,
    is_stage_confirmed,
    skip_checkpoint,
)
from backend.research_pipeline.models import (
    CheckpointStatus,
    PipelineStage,
    PipelineStatus,
)
from backend.research_pipeline.pipeline_state_machine import InvalidPipelineTransition


def test_create_checkpoint_is_pending():
    cp = create_checkpoint("p1", PipelineStage.WRITING)
    assert cp.project_id == "p1"
    assert cp.stage == PipelineStage.WRITING
    assert cp.status == CheckpointStatus.PENDING
    assert cp.confirmed_at is None
    assert cp.user_decision is None
    assert cp.revision_round == 0


def test_confirm_checkpoint_records_decision():
    cp = create_checkpoint("p1", PipelineStage.REVIEW)
    confirmed = confirm_checkpoint(cp, user_decision="minor")
    assert confirmed.status == CheckpointStatus.CONFIRMED
    assert confirmed.user_decision == "minor"
    assert confirmed.confirmed_at is not None
    assert cp.status == CheckpointStatus.PENDING  # 原对象不变（不可变）


def test_confirm_twice_rejected():
    cp = confirm_checkpoint(create_checkpoint("p1", PipelineStage.WRITING))
    with pytest.raises(CheckpointError):
        confirm_checkpoint(cp)


def test_skip_checkpoint():
    cp = skip_checkpoint(create_checkpoint("p1", PipelineStage.PLANNING))
    assert cp.status == CheckpointStatus.SKIPPED
    assert cp.confirmed_at is not None


def test_skip_twice_rejected():
    cp = skip_checkpoint(create_checkpoint("p1", PipelineStage.PLANNING))
    with pytest.raises(CheckpointError):
        skip_checkpoint(cp)


def test_init_pipeline_creates_first_checkpoint():
    state = init_pipeline("p1")
    assert state.current_stage == PipelineStage.IDEATION
    assert state.status == PipelineStatus.ACTIVE
    assert state.revision_round == 0
    assert len(state.checkpoints) == 1
    assert state.checkpoints[0].status == CheckpointStatus.PENDING


def test_advance_pipeline_confirms_and_creates_next():
    state = init_pipeline("p1")
    new_state = advance_pipeline(state, PipelineStage.LITERATURE)
    assert new_state.current_stage == PipelineStage.LITERATURE
    assert len(new_state.checkpoints) == 2
    assert new_state.checkpoints[0].status == CheckpointStatus.CONFIRMED
    assert new_state.checkpoints[1].status == CheckpointStatus.PENDING
    assert state.current_stage == PipelineStage.IDEATION  # 原状态不变


def test_advance_pipeline_rejects_illegal_transition():
    state = init_pipeline("p1")
    with pytest.raises(InvalidPipelineTransition):
        advance_pipeline(state, PipelineStage.WRITING)


def test_advance_to_revision_increments_round():
    state = init_pipeline("p1")
    for stage in (
        PipelineStage.LITERATURE,
        PipelineStage.PLANNING,
        PipelineStage.WRITING,
        PipelineStage.PRE_INTEGRITY,
        PipelineStage.REVIEW,
    ):
        state = advance_pipeline(state, stage)
    state = advance_pipeline(state, PipelineStage.REVISION, user_decision="major")
    assert state.current_stage == PipelineStage.REVISION
    assert state.revision_round == 1
    assert state.checkpoints[-1].revision_round == 1


def test_advance_to_finalize_marks_completed():
    state = init_pipeline("p1")
    for stage in (
        PipelineStage.LITERATURE,
        PipelineStage.PLANNING,
        PipelineStage.WRITING,
        PipelineStage.PRE_INTEGRITY,
        PipelineStage.REVIEW,
    ):
        state = advance_pipeline(state, stage)
    state = advance_pipeline(state, PipelineStage.FINALIZE, user_decision="accept")
    assert state.status == PipelineStatus.COMPLETED
    assert state.current_stage == PipelineStage.FINALIZE


def test_is_stage_confirmed():
    state = init_pipeline("p1")
    assert not is_stage_confirmed(state, PipelineStage.IDEATION)
    state = advance_pipeline(state, PipelineStage.LITERATURE)
    assert is_stage_confirmed(state, PipelineStage.IDEATION)
    assert not is_stage_confirmed(state, PipelineStage.LITERATURE)


def test_get_latest_checkpoint():
    state = init_pipeline("p1")
    state = advance_pipeline(state, PipelineStage.LITERATURE)
    latest = get_latest_checkpoint(state)
    assert latest is not None
    assert latest.stage == PipelineStage.LITERATURE


def test_advance_without_pending_checkpoint_rejected():
    state = init_pipeline("p1")
    state = advance_pipeline(state, PipelineStage.LITERATURE)
    drained = replace(
        state,
        checkpoints=tuple(
            confirm_checkpoint(cp) if cp.status == CheckpointStatus.PENDING else cp
            for cp in state.checkpoints
        ),
    )
    with pytest.raises(CheckpointError):
        advance_pipeline(drained, PipelineStage.PLANNING)
