"""分节写作（引用提取 / 确定性核验 / 生成）测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.research_ideation.models import RQBrief
from backend.research_writing.section_writer import (
    SectionWriter,
    count_words,
    extract_citation_keys,
    verify_section_citations,
)

pytestmark = pytest.mark.unit


def _brief() -> RQBrief:
    return RQBrief(
        research_question="大语言模型的幻觉检测",
        hypotheses=(),
        key_concepts=(),
        method_hints=(),
        seed_literature=(),
        user_intent="goal_oriented",
    )


def test_extract_citation_keys_ordered_unique():
    text = "A [cite:p1] B [cite:p2] C [cite:p1] D [cite:p3]"
    assert extract_citation_keys(text) == ("p1", "p2", "p3")
    assert extract_citation_keys("") == ()


def test_verify_rejects_unknown_keys():
    verdict = verify_section_citations(
        "模型会编造事实 [cite:p1]，也会 [cite:ghost]。",
        allowed_keys=("p1",),
        requires_citations=True,
        min_sources=1,
    )
    assert verdict["unknown_keys"] == ["ghost"]
    assert verdict["valid_keys"] == ["p1"]
    assert verdict["ok"] is False


def test_verify_requires_min_sources():
    verdict = verify_section_citations(
        "只有一处引用 [cite:p1]。",
        allowed_keys=("p1", "p2"),
        requires_citations=True,
        min_sources=2,
    )
    assert verdict["min_sources_ok"] is False
    assert verdict["ok"] is False

    ok_verdict = verify_section_citations(
        "两处引用 [cite:p1] 与 [cite:p2]。",
        allowed_keys=("p1", "p2"),
        requires_citations=True,
        min_sources=2,
    )
    assert ok_verdict["ok"] is True


def test_verify_without_citation_requirement():
    verdict = verify_section_citations(
        "本节为引言铺垫，无引用。",
        allowed_keys=(),
        requires_citations=False,
        min_sources=0,
    )
    assert verdict["min_sources_ok"] is True
    assert verdict["ok"] is True


def test_count_words_cjk_and_latin():
    assert count_words("幻觉检测") == 4
    assert count_words("LLM hallucination") == 2
    assert count_words("模型 LLM 幻觉") == 5


class _FakeLLM:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls = []

    async def chat(self, messages):
        self.calls.append(messages)
        return SimpleNamespace(content=self.content)


async def test_section_writer_passes_fulltext_hits_into_prompt():
    llm = _FakeLLM("正文 [cite:p1]。")
    plan = SimpleNamespace(
        id="intro",
        title="引言",
        summary="介绍研究背景",
        source_keys=("p1",),
        order=0,
    )
    writer = SectionWriter(llm)
    await writer.generate(
        _brief(),
        plan,
        papers=(),
        fulltext_hits=[
            SimpleNamespace(paper_key="p1", text="全文证据片段。", score=0.9)
        ],
    )
    user = llm.calls[0][1]["content"]
    assert "全文证据片段" in user
    assert "（全文）" in user


async def test_section_writer_generates_with_verification():
    llm = _FakeLLM("  模型幻觉普遍存在 [cite:p1]，且随温度上升 [cite:p2]。  ")
    plan = SimpleNamespace(
        id="intro",
        title="引言",
        summary="介绍研究背景",
        source_keys=("p1", "p2"),
        order=0,
    )
    template_section = SimpleNamespace(
        guidance="简述动机",
        target_words_min=100,
        target_words_max=300,
        requires_citations=True,
        min_sources=2,
    )

    writer = SectionWriter(llm)
    draft = await writer.generate(
        _brief(), plan, template_section=template_section, papers=()
    )

    assert draft.content.startswith("模型幻觉普遍存在")
    assert draft.content.endswith("。")  # strip 后无首尾空白
    assert draft.verification["ok"] is True
    assert draft.verification["citation_keys"] == ["p1", "p2"]
    assert draft.word_count > 0
    assert llm.calls
    assert llm.calls[0][0]["role"] == "system"
