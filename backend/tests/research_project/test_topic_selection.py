"""Tests for TopicSelectionService: gap identification and topic card generation."""

from unittest.mock import AsyncMock

import pytest

from backend.research_project.models import ResearchGap
from backend.research_project.topic_selection import TopicSelectionService


@pytest.fixture()
def mock_llm():
    return AsyncMock()


@pytest.fixture()
def service(mock_llm):
    return TopicSelectionService(llm_client=mock_llm)


async def test_identify_gaps_returns_research_gaps(service, mock_llm):
    mock_llm.chat.return_value = """
[
  {
    "description": "LLM 在专利检索中的系统性评估缺失",
    "evidence_refs": ["paper_001", "paper_002"],
    "theme": "LLM + 专利检索"
  }
]
"""
    literature_context = (
        "paper_001: 现有专利检索依赖关键词匹配...\n"
        "paper_002: LLM 在法律领域应用广泛但专利检索尚缺..."
    )
    gaps = await service.identify_gaps(literature_context)
    assert len(gaps) == 1
    assert gaps[0].theme == "LLM + 专利检索"
    assert "paper_001" in gaps[0].evidence_refs


async def test_generate_topic_cards_returns_cards(service, mock_llm):
    mock_llm.chat.return_value = """
[
  {
    "title": "基于 LLM Agent 的专利先验检索方法",
    "research_question": "LLM Agent 能否替代人工完成专利先验检索？",
    "gap_evidence": ["缺少自动化专利先验检索的系统评估"],
    "matched_pattern": "方法迁移",
    "feasibility": {"data_access": "high", "compute": "medium", "expertise": "medium", "time": "low"},
    "closest_prior_art": ["Smith 2024 - LLM for IP search"],
    "risk_notes": "LLM 幻觉可能影响检索准确性"
  }
]
"""
    gaps = [
        ResearchGap(
            description="LLM 在专利检索中的系统性评估缺失",
            evidence_refs=("paper_001",),
            theme="LLM + 专利检索",
        ),
    ]
    cards = await service.generate_topic_cards(gaps, domain_hint="计算机 + 知识产权")
    assert len(cards) == 1
    assert cards[0].matched_pattern == "方法迁移"
    assert cards[0].feasibility.data_access == "high"


async def test_matched_pattern_passed_through_unvalidated(service, mock_llm):
    mock_llm.chat.return_value = """
[
  {
    "title": "测试选题",
    "research_question": "测试问题",
    "gap_evidence": ["gap1"],
    "matched_pattern": "不存在的模式",
    "feasibility": {"data_access": "high", "compute": "high", "expertise": "high", "time": "high"},
    "closest_prior_art": [],
    "risk_notes": ""
  }
]
"""
    gaps = [ResearchGap(description="gap", evidence_refs=(), theme="t")]
    cards = await service.generate_topic_cards(gaps)
    assert cards[0].matched_pattern == "不存在的模式"


async def test_identify_gaps_handles_prose_then_fenced_json(service, mock_llm):
    mock_llm.chat.return_value = (
        "Here is the result:\n"
        "```json\n"
        "[\n"
        "  {\n"
        '    "description": "空白 A",\n'
        '    "evidence_refs": ["paper_010"],\n'
        '    "theme": "主题 A"\n'
        "  }\n"
        "]\n"
        "```\n"
    )
    gaps = await service.identify_gaps("paper_010: ...")
    assert len(gaps) == 1
    assert gaps[0].theme == "主题 A"
    assert gaps[0].evidence_refs == ("paper_010",)


async def test_identify_gaps_wraps_scalar_string_evidence(service, mock_llm):
    mock_llm.chat.return_value = """
[
  {
    "description": "空白 B",
    "evidence_refs": "paper_020",
    "theme": "主题 B"
  }
]
"""
    gaps = await service.identify_gaps("paper_020: ...")
    assert gaps[0].evidence_refs == ("paper_020",)


async def test_generate_topic_cards_prompt_contains_inputs(service, mock_llm):
    mock_llm.chat.return_value = "[]"
    gaps = [
        ResearchGap(
            description="独特空白描述 XYZ",
            evidence_refs=("p1",),
            theme="独特主题",
        ),
    ]
    await service.generate_topic_cards(gaps, domain_hint="独特领域提示")
    kwargs = mock_llm.chat.call_args.kwargs
    assert "方法迁移" in kwargs["system"]
    assert "独特领域提示" in kwargs["user"]
    assert "独特空白描述 XYZ" in kwargs["user"]
    assert "独特主题" in kwargs["user"]
