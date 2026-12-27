"""入口建议（entry-suggestion）纯函数测试。"""

from __future__ import annotations

from backend.research_pipeline.entry_suggestion import build_entry_suggestion
from backend.research_pipeline.models import PipelineStage


def test_empty_materials_recommends_ideation():
    result = build_entry_suggestion("p1")
    assert result["initialized"] is False
    assert result["recommended_stage"] == "ideation"
    assert result["materials"] == []
    assert result["gaps"] == []


def test_rq_brief_recommends_literature():
    result = build_entry_suggestion("p1", artifact_kinds=["rq_brief"])
    assert result["recommended_stage"] == "literature"
    assert any(m["kind"] == "rq_brief" for m in result["materials"])


def test_passport_pool_recommends_planning():
    result = build_entry_suggestion(
        "p1", artifact_kinds=["rq_brief", "passport"], passport_paper_count=12
    )
    assert result["recommended_stage"] == "planning"
    assert result["gaps"] == []


def test_outline_recommends_writing_with_literature_gap():
    result = build_entry_suggestion("p1", outline_count=5)
    assert result["recommended_stage"] == "writing"
    codes = [g["code"] for g in result["gaps"]]
    assert "missing_literature_pool" in codes


def test_writing_session_recommends_writing():
    result = build_entry_suggestion("p1", writing_statuses=["outlined"])
    assert result["recommended_stage"] == "writing"


def test_draft_recommends_pre_integrity_and_flags_literature_gap():
    result = build_entry_suggestion("p1", writing_statuses=["assembled"])
    assert result["recommended_stage"] == "pre_integrity"
    codes = [g["code"] for g in result["gaps"]]
    assert "missing_literature_pool" in codes
    assert "missing_draft" not in codes


def test_draft_artifact_with_pool_has_no_gaps():
    result = build_entry_suggestion(
        "p1", artifact_kinds=["draft"], passport_paper_count=3
    )
    assert result["recommended_stage"] == "pre_integrity"
    assert result["gaps"] == []


def test_review_report_recommends_revision():
    result = build_entry_suggestion("p1", artifact_kinds=["review_report"])
    assert result["recommended_stage"] == "revision"
    codes = [g["code"] for g in result["gaps"]]
    assert "missing_draft" in codes


def test_initialized_returns_current_stage():
    result = build_entry_suggestion(
        "p1",
        initialized=True,
        current_stage=PipelineStage.PLANNING,
        artifact_kinds=["rq_brief"],
    )
    assert result["initialized"] is True
    assert result["recommended_stage"] == "planning"
