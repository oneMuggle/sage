"""Tests for render_feasibility_report: Markdown feasibility report generation."""

from __future__ import annotations

from typing import Optional, Tuple

from backend.research_project.feasibility_report import render_feasibility_report
from backend.research_project.models import Feasibility, ResearchGap, TopicCard


def _gap(
    description: str = "LLM 在专利检索中的系统性评估缺失",
    evidence_refs: Tuple[str, ...] = ("paper_001", "paper_002"),
    theme: str = "LLM + 专利检索",
) -> ResearchGap:
    return ResearchGap(description=description, evidence_refs=evidence_refs, theme=theme)


def _card(
    title: str = "基于 LLM Agent 的专利先验检索方法",
    research_question: str = "LLM Agent 能否替代人工完成专利先验检索？",
    gap_evidence: Tuple[str, ...] = ("缺少自动化专利先验检索的系统评估",),
    matched_pattern: str = "方法迁移",
    feasibility: Optional[Feasibility] = None,
    closest_prior_art: Tuple[str, ...] = ("Smith 2024 - LLM for IP search",),
    risk_notes: str = "LLM 幻觉可能影响检索准确性",
) -> TopicCard:
    return TopicCard(
        title=title,
        research_question=research_question,
        gap_evidence=gap_evidence,
        matched_pattern=matched_pattern,
        feasibility=feasibility
        or Feasibility(data_access="high", compute="medium", expertise="medium", time="low"),
        closest_prior_art=closest_prior_art,
        risk_notes=risk_notes,
    )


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


def test_section_heading_order():
    report = render_feasibility_report("项目", [_gap()], [_card()])
    headings = [
        "# 可行性调研报告",
        "## 研究背景与问题定义",
        "## 文献现状综合分析",
        "## 研究空白与机会",
        "## 推荐选题方向",
        "## Closest Prior Art 对比表",
        "## 可行性评估",
    ]
    positions = [report.index(h) for h in headings]
    assert positions == sorted(positions)
    assert len(set(positions)) == len(headings)


def test_feasibility_label_mapping_all_levels():
    card = _card(
        feasibility=Feasibility(data_access="high", compute="medium", expertise="low", time="high")
    )
    report = render_feasibility_report("项目", [], [card])
    row = next(
        line
        for line in report.splitlines()
        if line.startswith(f"| {card.title} ") and "充足" in line
    )
    assert "| 充足 " in row
    assert "| 中等 " in row
    assert "| 受限 " in row


def test_rendered_field_content_appears():
    gap = _gap()
    card = _card()
    report = render_feasibility_report("项目", [gap], [card])
    assert gap.description in report
    assert gap.theme in report
    assert card.research_question in report
    assert card.matched_pattern in report
    for evidence in card.gap_evidence:
        assert evidence in report
    for prior in card.closest_prior_art:
        assert prior in report
    assert card.risk_notes in report


def test_empty_gaps_and_cards_fallbacks():
    report = render_feasibility_report("空项目", [], [])
    assert "（暂无文献分析数据）" in report
    assert "（暂无识别到的研究空白）" in report
    assert "（暂无选题卡片）" in report
    assert "（暂无数据）" in report


def test_risk_notes_empty_omits_block():
    card = _card(risk_notes="")
    report = render_feasibility_report("项目", [_gap()], [card])
    assert "**风险提示：**" not in report


def test_title_with_pipe_is_escaped_in_tables():
    card = _card(title="A | B 选题", closest_prior_art=(), risk_notes="")
    report = render_feasibility_report("项目", [_gap()], [card])
    assert "A \\| B 选题" in report
    row = next(line for line in report.splitlines() if "A \\| B 选题" in line and "未发现" in line)
    assert row.count(" | ") == 2


def test_description_with_newline_is_collapsed():
    gap = _gap(description="第一行\n第二行")
    report = render_feasibility_report("项目", [gap], [_card()])
    assert "第一行 第二行" in report
    assert "第一行\n第二行" not in report
