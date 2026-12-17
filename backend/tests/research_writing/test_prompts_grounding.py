# ruff: noqa: UP006, UP007, UP035, UP045
"""分节写作提示词：白名单卡片 + 相关性证据片段。"""
from __future__ import annotations

from types import SimpleNamespace

from backend.research_writing.prompts import build_section_writing_messages


def _brief():
    return SimpleNamespace(
        research_question="检索增强生成如何提升事实一致性？",
        hypotheses=("RAG 能降低幻觉率",),
        key_concepts=("检索增强", "事实一致性"),
        method_hints=(),
    )


def _paper(key: str, title: str, abstract: str):
    return SimpleNamespace(
        paper_key=key, title=title, year="2024", venue="ACL", abstract=abstract
    )


def _plan(keys):
    return SimpleNamespace(
        id="s1", title="相关工作", summary="检索增强生成综述", source_keys=tuple(keys)
    )


def test_whitelist_keys_all_rendered():
    papers = [
        _paper("p1", "RAG 综述", "检索增强生成的系统综述。"),
        _paper("p2", "其他", "蛋白质折叠。"),
    ]
    user = build_section_writing_messages(
        _brief(), _plan(["p1", "p2"]), papers=papers
    )[1]["content"]
    assert "[p1]" in user
    assert "[p2]" in user


def test_relevant_snippet_replaces_full_abstract_dump():
    long_abstract = "检索增强生成通过外部知识提升事实一致性。" * 30  # >400 字
    papers = [_paper("p1", "RAG", long_abstract)]
    user = build_section_writing_messages(
        _brief(), _plan(["p1"]), papers=papers
    )[1]["content"]
    assert "证据片段（按本章节相关性检索" in user
    assert long_abstract not in user
    assert "检索增强" in user


def test_irrelevant_paper_abstract_not_dumped():
    papers = [
        _paper("p1", "RAG", "检索增强生成的事实一致性。"),
        _paper("p2", "Bio", "蛋白质折叠的分子动力学模拟。" * 40),
    ]
    user = build_section_writing_messages(
        _brief(), _plan(["p1", "p2"]), papers=papers
    )[1]["content"]
    assert "蛋白质折叠的分子动力学模拟。蛋白质" not in user


def test_claims_rendered_with_verdict():
    papers = [_paper("p1", "RAG", "检索增强生成。")]
    claims = [
        {"text": "RAG 降低幻觉率。", "verdict": "supported", "citation_keys": ["p1"]}
    ]
    user = build_section_writing_messages(
        _brief(), _plan(["p1"]), papers=papers, claims=claims
    )[1]["content"]
    assert "[claim:supported]" in user
    assert "RAG 降低幻觉率" in user


def test_claims_outside_whitelist_are_excluded():
    """引用键不在本节白名单的 claim 不得注入（防引导模型产出非法引用）。"""
    papers = [_paper("p1", "RAG", "检索增强生成。")]
    claims = [
        {"text": "白名单内主张。", "verdict": "supported", "citation_keys": ["p1"]},
        {"text": "白名单外主张。", "verdict": "supported", "citation_keys": ["p2"]},
        {"text": "无引用键主张。", "verdict": "unverified", "citation_keys": []},
    ]
    user = build_section_writing_messages(
        _brief(), _plan(["p1"]), papers=papers, claims=claims
    )[1]["content"]
    assert "白名单内主张" in user
    assert "无引用键主张" in user
    assert "白名单外主张" not in user
    assert "引用键：p2" not in user


def test_fulltext_hits_injected_only_for_allowed_keys():
    from types import SimpleNamespace

    papers = [_paper("p1", "RAG", "检索增强生成。")]
    hits = [
        SimpleNamespace(paper_key="p1", text="白名单内全文证据。", score=0.9),
        SimpleNamespace(paper_key="p2", text="白名单外全文证据。", score=0.8),
        SimpleNamespace(paper_key=None, text="无键全文证据。", score=0.7),
    ]
    user = build_section_writing_messages(
        _brief(), _plan(["p1"]), papers=papers, fulltext_hits=hits
    )[1]["content"]
    assert "白名单内全文证据" in user
    assert "（全文）" in user
    assert "白名单外全文证据" not in user
    assert "无键全文证据" not in user


def test_system_prompt_carries_anti_leakage_directive():
    from backend.research_writing.prompts import SYSTEM_SECTION_WRITING

    assert "[MATERIAL GAP" in SYSTEM_SECTION_WRITING
    assert "材料隔离" in SYSTEM_SECTION_WRITING
    assert "事实性内容" in SYSTEM_SECTION_WRITING
    messages = build_section_writing_messages(_brief(), _plan(["p1"]), papers=[])
    assert "[MATERIAL GAP" in messages[0]["content"]


def test_style_profile_injected_as_soft_guidance():
    from backend.research_writing.style_profile import build_style_profile

    profile = build_style_profile(["The study found results. However, it may vary."])
    user = build_section_writing_messages(
        _brief(), _plan(["p1"]), style_profile=profile.to_dict()
    )[1]["content"]
    assert "风格校准" in user
    assert "学科规范" in user
    assert "however" in user
    plain = build_section_writing_messages(_brief(), _plan(["p1"]))[1]["content"]
    assert "风格校准" not in plain
