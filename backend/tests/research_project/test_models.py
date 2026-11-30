import uuid
from datetime import datetime, timezone

from backend.research_project.models import (
    Feasibility,
    OutputType,
    PhaseRecord,
    PhaseStatus,
    ResearchGap,
    ResearchPhase,
    ResearchProject,
    TopicCard,
)


def test_output_type_enum():
    assert OutputType.PAPER.value == "paper"
    assert OutputType.PATENT.value == "patent"
    assert OutputType.SOFTWARE_COPYRIGHT.value == "software_copyright"
    assert OutputType.MULTI.value == "multi"


def test_research_phase_enum():
    assert ResearchPhase.TOPIC_SELECTION.value == "topic_selection"
    assert ResearchPhase.LITERATURE_REVIEW.value == "literature_review"
    assert ResearchPhase.PLANNING.value == "planning"
    assert ResearchPhase.IMPLEMENTATION.value == "implementation"
    assert ResearchPhase.OUTPUT.value == "output"


def test_phase_status_enum():
    assert PhaseStatus.PENDING.value == "pending"
    assert PhaseStatus.ACTIVE.value == "active"
    assert PhaseStatus.COMPLETED.value == "completed"
    assert PhaseStatus.BLOCKED.value == "blocked"


def test_research_project_creation():
    project_id = uuid.uuid4()
    project = ResearchProject(
        id=project_id,
        title="测试研究项目",
        output_type=OutputType.PAPER,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=tuple(),  # noqa: C408 — 与 brief 逐字用例保持一致（空 tuple 断言）
    )
    assert project.id == project_id
    assert project.title == "测试研究项目"
    assert project.current_phase == ResearchPhase.TOPIC_SELECTION
    assert project.phases == ()


def test_phase_record_creation():
    now = datetime.now(timezone.utc)  # noqa: UP017 — datetime.UTC 仅 Py3.11+
    record = PhaseRecord(
        phase=ResearchPhase.TOPIC_SELECTION,
        status=PhaseStatus.ACTIVE,
        entered_at=now,
        completed_at=None,
        artifacts=tuple(),  # noqa: C408 — 与 brief 逐字用例保持一致（空 tuple）
    )
    assert record.phase == ResearchPhase.TOPIC_SELECTION
    assert record.status == PhaseStatus.ACTIVE
    assert record.completed_at is None


def test_research_gap_creation():
    gap = ResearchGap(
        description="缺少 LLM 在专利检索中的系统性评估",
        evidence_refs=("paper_001", "paper_002"),
        theme="LLM + 专利检索",
    )
    assert gap.description.startswith("缺少")
    assert len(gap.evidence_refs) == 2


def test_topic_card_creation():
    card = TopicCard(
        title="基于 LLM Agent 的专利先验检索方法",
        research_question="LLM Agent 能否替代人工完成专利先验检索？",
        gap_evidence=("缺少自动化专利先验检索的系统评估",),
        matched_pattern="方法迁移",
        feasibility=Feasibility(
            data_access="high",
            compute="medium",
            expertise="medium",
            time="low",
        ),
        closest_prior_art=("Smith 2024 - LLM for IP search",),
        risk_notes="LLM 幻觉可能影响检索准确性",
    )
    assert card.matched_pattern == "方法迁移"
    assert card.feasibility.data_access == "high"
