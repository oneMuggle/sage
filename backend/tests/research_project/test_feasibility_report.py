"""Tests for render_feasibility_report: Markdown feasibility report generation."""

from backend.research_project.feasibility_report import render_feasibility_report
from backend.research_project.models import Feasibility, ResearchGap, TopicCard


def test_render_report_contains_all_sections():
    gaps = [
        ResearchGap(
            description="LLM 在专利检索中的系统性评估缺失",
            evidence_refs=("paper_001", "paper_002"),
            theme="LLM + 专利检索",
        )
    ]
    cards = [
        TopicCard(
            title="基于 LLM Agent 的专利先验检索方法",
            research_question="LLM Agent 能否替代人工完成专利先验检索？",
            gap_evidence=("缺少自动化专利先验检索的系统评估",),
            matched_pattern="方法迁移",
            feasibility=Feasibility(
                data_access="high", compute="medium", expertise="medium", time="low"
            ),
            closest_prior_art=("Smith 2024 - LLM for IP search",),
            risk_notes="LLM 幻觉可能影响检索准确性",
        )
    ]
    report = render_feasibility_report(
        project_title="LLM 驱动的专利检索研究",
        gaps=gaps,
        cards=cards,
        literature_summary="现有文献主要集中在传统关键词检索方法...",
    )
    assert "# 可行性调研报告" in report
    assert "LLM 驱动的专利检索研究" in report
    assert "研究空白与机会" in report
    assert "推荐选题方向" in report
    assert "Closest Prior Art" in report
    assert "可行性评估" in report
    assert "Smith 2024" in report
