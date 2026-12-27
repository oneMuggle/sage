"""checkpoint 确认机制单元测试（显式确认语义）。"""

from dataclasses import replace

import pytest

from backend.research_pipeline.checkpoints import (
    MANDATORY_STAGES,
    CheckpointError,
    advance_pipeline,
    confirm_checkpoint,
    confirm_stage_checkpoint,
    create_checkpoint,
    find_current_checkpoint,
    get_latest_checkpoint,
    init_pipeline,
    is_stage_confirmed,
    reopen_stage,
    skip_checkpoint,
    skip_stage_checkpoint,
)
from backend.research_pipeline.models import (
    CheckpointStatus,
    PipelineStage,
    PipelineStatus,
)
from backend.research_pipeline.pipeline_state_machine import InvalidPipelineTransition


def _confirm_current(state, decision=None, note=None):
    cp = find_current_checkpoint(state)
    assert cp is not None
    return confirm_stage_checkpoint(state, cp.id, decision=decision, note=note)


def test_create_checkpoint_is_pending():
    cp = create_checkpoint("p1", PipelineStage.WRITING)
    assert cp.project_id == "p1"
    assert cp.stage == PipelineStage.WRITING
    assert cp.status == CheckpointStatus.PENDING
    assert cp.confirmed_at is None
    assert cp.user_decision is None
    assert cp.note is None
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


def test_find_current_checkpoint_returns_latest_for_stage():
    state = init_pipeline("p1")
    cp = find_current_checkpoint(state)
    assert cp is not None
    assert cp.stage == PipelineStage.IDEATION
    state = _confirm_current(state)
    state = advance_pipeline(state, PipelineStage.LITERATURE)
    current = find_current_checkpoint(state)
    assert current is not None
    assert current.stage == PipelineStage.LITERATURE
    assert current.status == CheckpointStatus.PENDING


def test_confirm_stage_checkpoint_records_decision_and_note():
    state = init_pipeline("p1")
    cp = find_current_checkpoint(state)
    assert cp is not None
    updated = confirm_stage_checkpoint(state, cp.id, decision="go", note="方向确认")
    confirmed = updated.checkpoints[0]
    assert confirmed.status == CheckpointStatus.CONFIRMED
    assert confirmed.user_decision == "go"
    assert confirmed.note == "方向确认"
    assert state.checkpoints[0].status == CheckpointStatus.PENDING  # 原状态不变


def test_confirm_stage_checkpoint_rejects_other_stage():
    state = init_pipeline("p1")
    stray = create_checkpoint("p1", PipelineStage.PLANNING)
    with pytest.raises(CheckpointError):
        confirm_stage_checkpoint(state, stray.id)


def test_confirm_stage_checkpoint_rejects_unknown_id():
    state = init_pipeline("p1")
    with pytest.raises(CheckpointError):
        confirm_stage_checkpoint(state, "nope")


def test_skip_stage_checkpoint_requires_reason():
    state = init_pipeline("p1")
    cp = find_current_checkpoint(state)
    assert cp is not None
    with pytest.raises(CheckpointError):
        skip_stage_checkpoint(state, cp.id, reason="   ")


def test_skip_stage_checkpoint_records_reason():
    state = init_pipeline("p1")
    cp = find_current_checkpoint(state)
    assert cp is not None
    updated = skip_stage_checkpoint(state, cp.id, reason="方向由导师指定")
    skipped = updated.checkpoints[0]
    assert skipped.status == CheckpointStatus.SKIPPED
    assert skipped.note == "方向由导师指定"


def test_skip_mandatory_stage_rejected():
    assert PipelineStage.REVIEW in MANDATORY_STAGES
    state = init_pipeline("p1", start_stage=PipelineStage.REVIEW)
    cp = find_current_checkpoint(state)
    assert cp is not None
    with pytest.raises(CheckpointError):
        skip_stage_checkpoint(state, cp.id, reason="想跳过")


def test_init_pipeline_creates_first_checkpoint():
    state = init_pipeline("p1")
    assert state.current_stage == PipelineStage.IDEATION
    assert state.status == PipelineStatus.ACTIVE
    assert state.revision_round == 0
    assert len(state.checkpoints) == 1
    assert state.checkpoints[0].status == CheckpointStatus.PENDING


def test_advance_without_confirm_rejected():
    state = init_pipeline("p1")
    with pytest.raises(CheckpointError):
        advance_pipeline(state, PipelineStage.LITERATURE)


def test_advance_after_confirm_creates_next_checkpoint():
    state = _confirm_current(init_pipeline("p1"))
    new_state = advance_pipeline(state, PipelineStage.LITERATURE)
    assert new_state.current_stage == PipelineStage.LITERATURE
    assert len(new_state.checkpoints) == 2
    assert new_state.checkpoints[0].status == CheckpointStatus.CONFIRMED
    assert new_state.checkpoints[1].status == CheckpointStatus.PENDING
    assert state.current_stage == PipelineStage.IDEATION  # 原状态不变


def test_advance_after_skip_allowed_for_optional_stage():
    state = init_pipeline("p1")
    cp = find_current_checkpoint(state)
    assert cp is not None
    state = skip_stage_checkpoint(state, cp.id, reason="无需确认")
    new_state = advance_pipeline(state, PipelineStage.LITERATURE)
    assert new_state.current_stage == PipelineStage.LITERATURE


def test_advance_pipeline_rejects_illegal_transition():
    state = _confirm_current(init_pipeline("p1"))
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
        state = _confirm_current(state, decision="major" if stage == PipelineStage.REVIEW else None)
        state = advance_pipeline(state, stage)
    state = _confirm_current(state, decision="major")
    state = advance_pipeline(state, PipelineStage.REVISION)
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
        state = _confirm_current(state, decision="accept" if stage == PipelineStage.REVIEW else None)
        state = advance_pipeline(state, stage)
    state = _confirm_current(state, decision="accept")
    state = advance_pipeline(state, PipelineStage.FINALIZE)
    assert state.status == PipelineStatus.COMPLETED
    assert state.current_stage == PipelineStage.FINALIZE


def test_is_stage_confirmed():
    state = init_pipeline("p1")
    assert not is_stage_confirmed(state, PipelineStage.IDEATION)
    state = _confirm_current(state)
    state = advance_pipeline(state, PipelineStage.LITERATURE)
    assert is_stage_confirmed(state, PipelineStage.IDEATION)
    assert not is_stage_confirmed(state, PipelineStage.LITERATURE)


def test_get_latest_checkpoint():
    state = init_pipeline("p1")
    state = _confirm_current(state)
    state = advance_pipeline(state, PipelineStage.LITERATURE)
    latest = get_latest_checkpoint(state)
    assert latest is not None
    assert latest.stage == PipelineStage.LITERATURE


def test_advance_without_current_checkpoint_rejected():
    state = init_pipeline("p1")
    state = _confirm_current(state)
    state = advance_pipeline(state, PipelineStage.LITERATURE)
    drained = replace(state, checkpoints=())
    with pytest.raises(CheckpointError):
        advance_pipeline(drained, PipelineStage.PLANNING)


def test_reopen_stage_back_appends_pending_checkpoint():
    state = init_pipeline("p1")
    state = _confirm_current(state)
    state = advance_pipeline(state, PipelineStage.LITERATURE)
    state = _confirm_current(state)
    state = advance_pipeline(state, PipelineStage.PLANNING)
    history_len = len(state.checkpoints)

    reopened = reopen_stage(state, PipelineStage.LITERATURE, reason="  补文献  ")
    assert reopened.current_stage == PipelineStage.LITERATURE
    assert reopened.status == PipelineStatus.ACTIVE
    assert len(reopened.checkpoints) == history_len + 1
    cp = find_current_checkpoint(reopened)
    assert cp.stage == PipelineStage.LITERATURE
    assert cp.status == CheckpointStatus.PENDING
    assert cp.note == "补文献"
    # 历史 checkpoint 保留（先前一次 literature checkpoint 仍在）
    assert (
        sum(
            1
            for item in reopened.checkpoints
            if item.stage == PipelineStage.LITERATURE
        )
        == 2
    )
    # 原状态不被修改
    assert state.current_stage == PipelineStage.PLANNING


def test_reopen_stage_same_stage_rearms_pending():
    state = init_pipeline("p1")
    state = _confirm_current(state)
    state = advance_pipeline(state, PipelineStage.LITERATURE)
    state = _confirm_current(state)
    assert find_current_checkpoint(state).status == CheckpointStatus.CONFIRMED

    reopened = reopen_stage(state, PipelineStage.LITERATURE)
    cp = find_current_checkpoint(reopened)
    assert cp.status == CheckpointStatus.PENDING
    assert cp.note is None
    assert reopened.current_stage == PipelineStage.LITERATURE


def test_reopen_stage_forward_jump_rejected():
    state = init_pipeline("p1")
    with pytest.raises(InvalidPipelineTransition, match="不能向前跳转"):
        reopen_stage(state, PipelineStage.REVIEW)


def test_reopen_stage_reactivates_completed():
    state = init_pipeline("p1", start_stage=PipelineStage.POST_INTEGRITY)
    state = _confirm_current(state)
    state = advance_pipeline(state, PipelineStage.FINALIZE)
    assert state.status == PipelineStatus.COMPLETED

    reopened = reopen_stage(state, PipelineStage.POST_INTEGRITY)
    assert reopened.status == PipelineStatus.ACTIVE
    assert reopened.current_stage == PipelineStage.POST_INTEGRITY


# ── max_revision_rounds 可配 / jump_to_stage / complete_pipeline ────────────


def _jump(state, target, reason=None):
    from backend.research_pipeline.checkpoints import jump_to_stage

    return jump_to_stage(state, target, reason=reason)


def test_init_pipeline_rejects_bad_max_revision_rounds():
    for bad in (0, 6):
        with pytest.raises(ValueError, match="max_revision_rounds"):
            init_pipeline("p1", max_revision_rounds=bad)
    for ok in (1, 5):
        state = init_pipeline("p1", max_revision_rounds=ok)
        assert state.max_revision_rounds == ok


def test_advance_uses_state_max_revision_rounds():
    state = init_pipeline(
        "p1", start_stage=PipelineStage.REVISION, max_revision_rounds=3
    )
    state = replace(state, revision_round=2)
    state = _confirm_current(state)
    # revision_round=2 < max=3 → REVISION→REVIEW 合法
    assert advance_pipeline(state, PipelineStage.REVIEW).current_stage == PipelineStage.REVIEW
    capped = replace(state, revision_round=3)
    with pytest.raises(InvalidPipelineTransition):
        advance_pipeline(capped, PipelineStage.REVIEW)


def test_jump_forward_skips_non_mandatory_stages():
    state = init_pipeline("p1")
    jumped = _jump(state, PipelineStage.WRITING, reason="已有初稿")
    assert jumped.current_stage == PipelineStage.WRITING
    assert jumped.status == PipelineStatus.ACTIVE
    by_stage = {}
    for cp in jumped.checkpoints:
        by_stage.setdefault(cp.stage, cp)
    assert by_stage[PipelineStage.IDEATION].status == CheckpointStatus.SKIPPED
    assert by_stage[PipelineStage.LITERATURE].status == CheckpointStatus.SKIPPED
    assert by_stage[PipelineStage.PLANNING].status == CheckpointStatus.SKIPPED
    assert by_stage[PipelineStage.WRITING].status == CheckpointStatus.PENDING
    assert by_stage[PipelineStage.LITERATURE].note == "已有初稿"
    assert by_stage[PipelineStage.PLANNING].note == "已有初稿"


def test_jump_default_skip_note():
    jumped = _jump(init_pipeline("p1"), PipelineStage.WRITING)
    by_stage = {}
    for cp in jumped.checkpoints:
        by_stage.setdefault(cp.stage, cp)
    assert by_stage[PipelineStage.LITERATURE].note == "向前跳转跳过"


def test_jump_clamps_at_mandatory_stage():
    jumped = _jump(init_pipeline("p1"), PipelineStage.REVISION)
    assert jumped.current_stage == PipelineStage.PRE_INTEGRITY
    by_stage = {}
    for cp in jumped.checkpoints:
        by_stage.setdefault(cp.stage, cp)
    assert by_stage[PipelineStage.WRITING].status == CheckpointStatus.SKIPPED
    assert by_stage[PipelineStage.PRE_INTEGRITY].status == CheckpointStatus.PENDING

    review_state = _confirm_current(
        init_pipeline("p1", start_stage=PipelineStage.REVIEW)
    )
    jumped2 = _jump(review_state, PipelineStage.FINALIZE)
    assert jumped2.current_stage == PipelineStage.POST_INTEGRITY
    assert jumped2.checkpoints[-2].stage == PipelineStage.REVISION
    assert jumped2.checkpoints[-2].status == CheckpointStatus.SKIPPED
    assert jumped2.checkpoints[-1].stage == PipelineStage.POST_INTEGRITY
    assert jumped2.checkpoints[-1].status == CheckpointStatus.PENDING


def test_jump_rejects_backward_and_same():
    from backend.research_pipeline.checkpoints import jump_to_stage

    state = init_pipeline("p1", start_stage=PipelineStage.PLANNING)
    for target in (PipelineStage.PLANNING, PipelineStage.IDEATION):
        with pytest.raises(InvalidPipelineTransition):
            jump_to_stage(state, target)


def test_jump_blocked_when_current_mandatory_pending():
    from backend.research_pipeline.checkpoints import jump_to_stage

    state = init_pipeline("p1", start_stage=PipelineStage.PRE_INTEGRITY)
    with pytest.raises(CheckpointError):
        jump_to_stage(state, PipelineStage.REVISION)


def test_jump_preserves_max_revision_rounds():
    state = init_pipeline("p1", max_revision_rounds=4)
    jumped = _jump(state, PipelineStage.PLANNING)
    assert jumped.max_revision_rounds == 4


def test_complete_pipeline_sets_completed_idempotent():
    from backend.research_pipeline.checkpoints import complete_pipeline

    state = init_pipeline("p1")
    done = complete_pipeline(state)
    assert done.status == PipelineStatus.COMPLETED
    assert done.current_stage == PipelineStage.IDEATION
    again = complete_pipeline(done)
    assert again == done


def test_jump_to_finalize_marks_completed():
    state = init_pipeline("p1", start_stage=PipelineStage.POST_INTEGRITY)
    state = _confirm_current(state)
    jumped = _jump(state, PipelineStage.FINALIZE)
    assert jumped.current_stage == PipelineStage.FINALIZE
    assert jumped.status == PipelineStatus.COMPLETED


def test_jump_into_revision_increments_round():
    state = init_pipeline("p1", start_stage=PipelineStage.REVIEW)
    state = _confirm_current(state, decision="minor")
    jumped = _jump(state, PipelineStage.REVISION)
    assert jumped.current_stage == PipelineStage.REVISION
    assert jumped.revision_round == 1
    assert jumped.checkpoints[-1].revision_round == 1


# ── 信任模式（auto_advance / awareness guard）──────────────────────────────


def test_advance_auto_confirms_non_mandatory_in_trust_mode():
    state = init_pipeline("p1", auto_advance=True)
    new_state = advance_pipeline(state, PipelineStage.LITERATURE)
    assert new_state.current_stage == PipelineStage.LITERATURE
    first = new_state.checkpoints[0]
    assert first.status == CheckpointStatus.CONFIRMED
    assert first.user_decision == "auto"
    assert new_state.auto_advance is True
    assert new_state.auto_advance_streak == 1


def test_advance_mandatory_still_requires_explicit_in_trust_mode():
    state = init_pipeline(
        "p1", start_stage=PipelineStage.PRE_INTEGRITY, auto_advance=True
    )
    with pytest.raises(CheckpointError, match="尚未确认"):
        advance_pipeline(state, PipelineStage.REVIEW)


def test_advance_guard_requires_explicit_after_four_autos():
    state = init_pipeline("p1", auto_advance=True)
    state = replace(state, auto_advance_streak=4)
    with pytest.raises(CheckpointError, match="显式确认"):
        advance_pipeline(state, PipelineStage.LITERATURE)


def test_explicit_confirm_resets_auto_streak():
    state = init_pipeline("p1", auto_advance=True)
    state = advance_pipeline(state, PipelineStage.LITERATURE)
    assert state.auto_advance_streak == 1
    state = _confirm_current(state)
    assert state.auto_advance_streak == 0


def test_skip_allows_blank_reason_in_trust_mode():
    state = init_pipeline("p1", auto_advance=True)
    cp = find_current_checkpoint(state)
    skipped = skip_stage_checkpoint(state, cp.id, reason="")
    assert skipped.checkpoints[0].status == CheckpointStatus.SKIPPED
    assert skipped.checkpoints[0].note == "信任模式跳过"
    assert skipped.auto_advance_streak == 0

    plain = init_pipeline("p2")
    plain_cp = find_current_checkpoint(plain)
    with pytest.raises(CheckpointError):
        skip_stage_checkpoint(plain, plain_cp.id, reason="")


def test_set_auto_advance_toggles_and_resets_streak():
    from backend.research_pipeline.checkpoints import set_auto_advance

    state = replace(init_pipeline("p1"), auto_advance_streak=2)
    enabled = set_auto_advance(state, True)
    assert enabled.auto_advance is True
    assert enabled.auto_advance_streak == 0
    disabled = set_auto_advance(replace(enabled, auto_advance_streak=1), False)
    assert disabled.auto_advance is False
    assert disabled.auto_advance_streak == 0


def test_init_pipeline_auto_advance_param():
    state = init_pipeline("p1", auto_advance=True)
    assert state.auto_advance is True
    assert state.auto_advance_streak == 0


def test_reopen_resets_streak_keeps_flag():
    state = init_pipeline("p1", auto_advance=True)
    state = advance_pipeline(state, PipelineStage.LITERATURE)
    state = advance_pipeline(state, PipelineStage.PLANNING)
    reopened = reopen_stage(state, PipelineStage.LITERATURE)
    assert reopened.auto_advance is True
    assert reopened.auto_advance_streak == 0


def test_jump_resets_streak_keeps_auto_flag():
    state = init_pipeline("p1", auto_advance=True)
    state = replace(state, auto_advance_streak=2)
    jumped = _jump(state, PipelineStage.PLANNING)
    assert jumped.auto_advance is True
    assert jumped.auto_advance_streak == 0


def test_set_auto_advance_same_value_is_noop():
    from backend.research_pipeline.checkpoints import set_auto_advance

    state = replace(init_pipeline("p1", auto_advance=True), auto_advance_streak=2)
    same = set_auto_advance(state, True)
    assert same is state
    assert same.auto_advance_streak == 2


def test_guard_boundary_fourth_auto_allows_fifth_requires_explicit():
    state = init_pipeline("p1", auto_advance=True)
    state = replace(state, auto_advance_streak=3)
    state = advance_pipeline(state, PipelineStage.LITERATURE)
    assert state.auto_advance_streak == 4
    with pytest.raises(CheckpointError, match="显式确认"):
        advance_pipeline(state, PipelineStage.PLANNING)


def test_skip_mandatory_rejected_even_in_trust_mode_blank_reason():
    state = init_pipeline(
        "p1", start_stage=PipelineStage.REVIEW, auto_advance=True
    )
    cp = find_current_checkpoint(state)
    with pytest.raises(CheckpointError, match="强制确认阶段"):
        skip_stage_checkpoint(state, cp.id, reason="")
