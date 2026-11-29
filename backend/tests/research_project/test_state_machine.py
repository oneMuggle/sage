"""状态机逻辑测试 — 阶段转换规则与记录构建。"""

from datetime import datetime, timezone

import pytest

from backend.research_project.models import (
    PhaseRecord,
    PhaseStatus,
    ResearchPhase,
)
from backend.research_project.state_machine import (
    InvalidPhaseTransition,
    build_next_phase_record,
    validate_transition,
)


def test_valid_forward_transition():
    validate_transition(ResearchPhase.TOPIC_SELECTION, ResearchPhase.LITERATURE_REVIEW)


def test_invalid_skip_phase():
    with pytest.raises(InvalidPhaseTransition):
        validate_transition(ResearchPhase.TOPIC_SELECTION, ResearchPhase.PLANNING)


def test_invalid_backward_transition():
    with pytest.raises(InvalidPhaseTransition):
        validate_transition(ResearchPhase.LITERATURE_REVIEW, ResearchPhase.TOPIC_SELECTION)


def test_build_next_phase_record():
    record = build_next_phase_record(ResearchPhase.LITERATURE_REVIEW)
    assert record.phase == ResearchPhase.LITERATURE_REVIEW
    assert record.status == PhaseStatus.ACTIVE
    assert record.entered_at is not None
    assert record.completed_at is None


def test_build_completed_phase_record():
    now = datetime.now(timezone.utc)
    record = build_next_phase_record(
        ResearchPhase.TOPIC_SELECTION,
        completed=True,
        completed_at=now,
    )
    assert record.status == PhaseStatus.COMPLETED
    assert record.completed_at == now
