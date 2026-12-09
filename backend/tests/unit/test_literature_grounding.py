# ruff: noqa: UP006, UP007, UP035, UP045
"""grounding 纯函数测试：分词 / 打分 / 预算 / 确定性 / 渲染。"""
from __future__ import annotations

from backend.literature.grounding import (
    EvidenceUnit,
    build_grounding_block,
    build_units,
    query_terms,
    render_units,
    select_units,
    split_sentences,
)


def _paper(key: str, abstract: str, title: str = "") -> dict:
    return {"paper_key": key, "title": title or key, "abstract": abstract}


def test_split_sentences_handles_cjk_and_ascii() -> None:
    parts = split_sentences("第一句。第二句！Third one. Fourth?  ")
    assert parts == ["第一句。", "第二句！", "Third one.", "Fourth?"]


def test_query_terms_uses_cjk_bigrams_and_ascii_words() -> None:
    terms = query_terms("检索增强 RAG retrieval")
    assert "检索" in terms
    assert "索增" in terms
    assert "rag" in terms
    assert "retrieval" in terms
    assert "r" not in terms  # ASCII 单词至少 2 字符


def test_relevant_abstract_ranks_first() -> None:
    papers = [
        _paper("pa", "本文研究蛋白质折叠的分子动力学。"),
        _paper("pb", "检索增强生成通过外部知识提升事实一致性。"),
    ]
    units = build_units(papers, ())
    selected = select_units(units, "检索增强生成的事实一致性", max_units=2)
    assert selected[0].paper_key == "pb"


def test_budget_limits_units_and_chars() -> None:
    papers = [_paper(f"p{i}", "检索增强生成的事实一致性研究。" * 20) for i in range(5)]
    units = build_units(papers, (), snippet_chars=50)
    selected = select_units(units, "检索增强", max_units=3, max_chars=120)
    assert len(selected) <= 3
    assert sum(len(unit.text) for unit in selected) <= 120


def test_selection_is_deterministic_across_runs() -> None:
    papers = [_paper("pa", "甲方向。"), _paper("pb", "甲方向。")]  # 同分
    units = build_units(papers, ())
    first = [unit.paper_key for unit in select_units(units, "甲方向", max_units=2)]
    second = [unit.paper_key for unit in select_units(units, "甲方向", max_units=2)]
    assert first == second == ["pa", "pb"]


def test_claims_are_guaranteed_even_without_overlap() -> None:
    claims = [
        {"text": "完全无关的主张甲。", "verdict": "supported", "citation_keys": ["p1"]},
        {"text": "无关的主张乙。", "verdict": "unverified", "citation_keys": []},
    ]
    papers = [_paper("p1", "检索增强生成的背景介绍。")]
    block = build_grounding_block("检索增强", papers, claims, max_claim_units=1)
    assert "完全无关的主张甲" in block  # 零相关但 supported 优先保留 1 条


def test_render_units_formats_claim_and_abstract() -> None:
    units = [
        EvidenceUnit(
            kind="claim", text="甲", citation_keys=("k1", "k2"), verdict="supported"
        ),
        EvidenceUnit(kind="abstract", text="乙", paper_key="p9"),
    ]
    rendered = render_units(units)
    assert "[claim:supported] 甲（引用键：k1、k2）" in rendered
    assert "[p9] 乙" in rendered


def test_empty_inputs_return_empty_block() -> None:
    assert build_grounding_block("查询", (), ()) == ""
