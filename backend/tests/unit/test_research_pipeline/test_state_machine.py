"""流水线状态机单元测试。"""

import pytest

from backend.research_pipeline.models import PIPELINE_STAGE_ORDER, PipelineStage
from backend.research_pipeline.pipeline_state_machine import (
    MAX_REVISION_ROUNDS,
    InvalidPipelineTransition,
    get_next_stage,
    next_sequential_stage,
    validate_transition,
)


def test_stage_order_is_linear():
    assert len(PIPELINE_STAGE_ORDER) == 9
    assert PIPELINE_STAGE_ORDER[0] == PipelineStage.IDEATION
    assert PIPELINE_STAGE_ORDER[-1] == PipelineStage.FINALIZE


def test_sequential_transition_allowed():
    validate_transition(PipelineStage.IDEATION, PipelineStage.LITERATURE)
    validate_transition(PipelineStage.WRITING, PipelineStage.PRE_INTEGRITY)


def test_skipping_stage_rejected():
    with pytest.raises(InvalidPipelineTransition):
        validate_transition(PipelineStage.IDEATION, PipelineStage.WRITING)


def test_integrity_fail_backtracks_to_writing():
    validate_transition(PipelineStage.PRE_INTEGRITY, PipelineStage.WRITING)


def test_review_accept_goes_to_finalize():
    validate_transition(PipelineStage.REVIEW, PipelineStage.FINALIZE)


def test_review_minor_goes_to_revision():
    validate_transition(PipelineStage.REVIEW, PipelineStage.REVISION)


def test_finalize_is_terminal():
    with pytest.raises(InvalidPipelineTransition):
        validate_transition(PipelineStage.FINALIZE, PipelineStage.REVISION)


def test_revision_to_review_allowed_before_cap():
    validate_transition(PipelineStage.REVISION, PipelineStage.REVIEW, revision_round=1)


def test_revision_to_review_blocked_at_cap():
    with pytest.raises(InvalidPipelineTransition):
        validate_transition(
            PipelineStage.REVISION,
            PipelineStage.REVIEW,
            revision_round=MAX_REVISION_ROUNDS,
        )


def test_get_next_stage_integrity_branch():
    assert (
        get_next_stage(PipelineStage.PRE_INTEGRITY, integrity_passed=True)
        == PipelineStage.REVIEW
    )
    assert (
        get_next_stage(PipelineStage.PRE_INTEGRITY, integrity_passed=False)
        == PipelineStage.WRITING
    )
    assert (
        get_next_stage(PipelineStage.POST_INTEGRITY, integrity_passed=True)
        == PipelineStage.FINALIZE
    )
    assert (
        get_next_stage(PipelineStage.POST_INTEGRITY, integrity_passed=False)
        == PipelineStage.REVISION
    )


def test_get_next_stage_requires_integrity_flag():
    with pytest.raises(InvalidPipelineTransition):
        get_next_stage(PipelineStage.PRE_INTEGRITY)


def test_get_next_stage_review_decisions():
    assert (
        get_next_stage(PipelineStage.REVIEW, decision="accept") == PipelineStage.FINALIZE
    )
    assert get_next_stage(PipelineStage.REVIEW, decision="minor") == PipelineStage.REVISION
    assert get_next_stage(PipelineStage.REVIEW, decision="major") == PipelineStage.REVISION


def test_get_next_stage_reject_terminates():
    with pytest.raises(InvalidPipelineTransition):
        get_next_stage(PipelineStage.REVIEW, decision="reject")


def test_get_next_stage_unknown_decision_rejected():
    with pytest.raises(InvalidPipelineTransition):
        get_next_stage(PipelineStage.REVIEW, decision="maybe")


def test_get_next_stage_sequential():
    assert get_next_stage(PipelineStage.IDEATION) == PipelineStage.LITERATURE


def test_get_next_stage_revision_defaults_to_post_integrity():
    assert get_next_stage(PipelineStage.REVISION) == PipelineStage.POST_INTEGRITY


def test_next_sequential_stage():
    assert next_sequential_stage(PipelineStage.WRITING) == PipelineStage.PRE_INTEGRITY
    assert next_sequential_stage(PipelineStage.FINALIZE) is None
