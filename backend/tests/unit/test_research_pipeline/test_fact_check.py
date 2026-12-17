"""事实核查（fact_check.py）测试。"""

from __future__ import annotations

import asyncio
import json

from backend.research_pipeline.fact_check import (
    build_claim_prompt,
    extract_claims,
    parse_fact_verdict,
    run_fact_check,
)

PAPER = {
    "paper_key": "p1",
    "title": "LLM Hallucination Survey",
    "abstract": "大语言模型在长文本任务上容易产生事实性幻觉，需要检测方法。",
}


def test_extract_claims_splits_and_filters():
    draft = (
        "# 标题\n\n"
        "- 第一个论断：大语言模型会产生幻觉现象。\n"
        "1. 第二个论断包含足够的长度用于核查！\n"
        "短句。\n"
        "第一个论断：大语言模型会产生幻觉现象。\n"
    )
    claims = extract_claims(draft)
    assert claims == [
        "第一个论断：大语言模型会产生幻觉现象。",
        "第二个论断包含足够的长度用于核查！",
    ]


def test_extract_claims_respects_max_claims():
    draft = "\n".join(f"这是第{i}条足够长的核查论断内容。" for i in range(5))
    claims = extract_claims(draft, max_claims=2)
    assert len(claims) == 2


def test_extract_claims_keeps_decimals_abbreviations_and_urls():
    draft = (
        "The model achieves 92.4% accuracy in tests. "
        "See e.g. Smith et al. 2020 for details. "
        "Visit https://example.com/a.b for more."
    )
    claims = extract_claims(draft)
    assert claims == [
        "The model achieves 92.4% accuracy in tests.",
        "See e.g. Smith et al. 2020 for details.",
        "Visit https://example.com/a.b for more.",
    ]


def test_parse_fact_verdict_valid_json():
    parsed = parse_fact_verdict(
        json.dumps(
            {
                "verdict": "supported",
                "basis": "论文明确支持",
                "correction": "",
                "sources": ["p1"],
            },
            ensure_ascii=False,
        )
    )
    assert parsed == {
        "verdict": "supported",
        "basis": "论文明确支持",
        "correction": "",
        "sources": ["p1"],
    }


def test_parse_fact_verdict_tolerates_fence_and_string_sources():
    raw = (
        '```json\n{"verdict": "partially_supported", "basis": "部分支持", '
        '"correction": "补充前提", "sources": "p1"}\n```'
    )
    parsed = parse_fact_verdict(raw)
    assert parsed["verdict"] == "partially_supported"
    assert parsed["sources"] == ["p1"]
    assert parsed["correction"] == "补充前提"


def test_parse_fact_verdict_single_line_fence():
    raw = '```json {"verdict": "supported", "basis": "ok"}```'
    parsed = parse_fact_verdict(raw)
    assert parsed["verdict"] == "supported"
    assert parsed["basis"] == "ok"


def test_parse_fact_verdict_unknown_verdict_and_invalid_json():
    unknown = parse_fact_verdict(json.dumps({"verdict": "maybe", "basis": "x"}))
    assert unknown["verdict"] == "unverifiable"
    assert "parse_error" in unknown["basis"]

    invalid = parse_fact_verdict("不是 JSON")
    assert invalid["verdict"] == "unverifiable"
    assert invalid["basis"].startswith("parse_error")


def test_build_claim_prompt_contains_evidence_block():
    prompt = build_claim_prompt("论断 X", "<<EVIDENCE>>\n- [p1] 证据\n<<END_EVIDENCE>>")
    assert "论断：论断 X" in prompt
    assert "<<EVIDENCE>>" in prompt
    assert "supported|partially_supported|unsupported|unverifiable" in prompt


def test_run_fact_check_without_evidence_skips_llm():
    calls = []

    async def llm(prompt: str) -> str:
        calls.append(prompt)
        return "{}"

    result = asyncio.run(
        run_fact_check(
            "大语言模型在长文本任务上容易产生事实性幻觉。",
            papers=[],
            claims=[],
            llm_call=llm,
        )
    )
    assert calls == []
    assert len(result["claims"]) == 1
    assert result["claims"][0]["verdict"] == "unverifiable"
    assert result["summary"] == {
        "total": 1,
        "supported": 0,
        "partially_supported": 0,
        "unsupported": 0,
        "unverifiable": 1,
    }
    assert result["paper_count"] == 0


def test_run_fact_check_judges_and_filters_sources():
    async def llm(prompt: str) -> str:
        assert "事实性幻觉" in prompt
        return json.dumps(
            {
                "verdict": "supported",
                "basis": "综述明确讨论该现象",
                "correction": "",
                "sources": ["p1", "ghost"],
            },
            ensure_ascii=False,
        )

    result = asyncio.run(
        run_fact_check(
            "大语言模型会产生幻觉现象。",
            papers=[PAPER],
            claims=[],
            llm_call=llm,
        )
    )
    item = result["claims"][0]
    assert item["verdict"] == "supported"
    assert item["sources"] == ["p1"]
    assert result["summary"]["supported"] == 1
    assert result["paper_count"] == 1


def test_run_fact_check_irrelevant_papers_are_not_evidence():
    calls = []
    unrelated = {
        "paper_key": "p9",
        "title": "Quantum",
        "abstract": "Quantum chromodynamics describes the strong interaction.",
    }

    async def llm(prompt: str) -> str:
        calls.append(prompt)
        return "{}"

    result = asyncio.run(
        run_fact_check(
            "The stock market rose 5 percent yesterday.",
            papers=[unrelated],
            claims=[],
            llm_call=llm,
        )
    )
    assert calls == []
    basis = result["claims"][0]["basis"]
    assert result["claims"][0]["verdict"] == "unverifiable"
    assert "llm_error" not in basis
    assert "parse_error" not in basis


def test_run_fact_check_llm_error_is_unverifiable():
    async def llm(prompt: str) -> str:
        raise RuntimeError("boom")

    result = asyncio.run(
        run_fact_check(
            "大语言模型会产生幻觉现象。",
            papers=[PAPER],
            claims=[],
            llm_call=llm,
        )
    )
    item = result["claims"][0]
    assert item["verdict"] == "unverifiable"
    assert "llm_error" in item["basis"]


def test_run_fact_check_uses_fulltext_factory():
    seen_queries = []

    async def factory(claim: str):
        seen_queries.append(claim)
        return []

    async def llm(prompt: str) -> str:
        return json.dumps({"verdict": "unverifiable", "basis": "证据不足"})

    result = asyncio.run(
        run_fact_check(
            "大语言模型会产生幻觉现象。",
            papers=[],
            claims=[],
            fulltext_hits_factory=factory,
            llm_call=llm,
        )
    )
    assert seen_queries == ["大语言模型会产生幻觉现象。"]
    assert result["claims"][0]["verdict"] == "unverifiable"
