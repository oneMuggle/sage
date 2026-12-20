"""事实核查（fact_check.py）测试。"""

from __future__ import annotations

import asyncio
import json

from backend.research_pipeline.fact_check import (
    build_claim_prompt,
    classify_claim_audit,
    extract_claims,
    parse_fact_verdict,
    run_fact_check,
    scan_uncited_assertions,
    select_claims_for_audit,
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
        "defect_stage": "not_applicable",
        "retrieval_method": "not_attempted",
    }


def test_parse_fact_verdict_defect_stage_and_retrieval_method():
    raw = json.dumps(
        {
            "verdict": "unsupported",
            "basis": "转述失实",
            "defect_stage": "synthesis_overclaim",
            "retrieval_method": "evidence_found",
        }
    )
    parsed = parse_fact_verdict(raw)
    assert parsed["defect_stage"] == "synthesis_overclaim"
    assert parsed["retrieval_method"] == "evidence_found"
    # 非法枚举回落默认值
    bad = parse_fact_verdict(
        json.dumps({"verdict": "supported", "defect_stage": "bogus", "retrieval_method": "x"})
    )
    assert bad["defect_stage"] == "not_applicable"
    assert bad["retrieval_method"] == "not_attempted"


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


def test_classify_claim_audit_severities():
    high_overclaim = classify_claim_audit(
        {"verdict": "unsupported", "defect_stage": "synthesis_overclaim"}
    )
    assert high_overclaim["severity"] == "high"
    assert high_overclaim["warn_kind"] == "claim_not_supported"
    assert high_overclaim["blocks_export"] is True

    negative = classify_claim_audit(
        {"verdict": "unsupported", "defect_stage": "negative_constraint_violation"}
    )
    assert negative["warn_kind"] == "negative_constraint_violation"
    assert negative["blocks_export"] is True

    fabricated = classify_claim_audit(
        {
            "verdict": "unverifiable",
            "retrieval_method": "not_found",
            "claim": "该方法已被证明有效 [cite:p9]。",
        }
    )
    assert fabricated["warn_kind"] == "fabricated_reference"
    assert fabricated["blocks_export"] is True

    # 无引用的 unverifiable 不算 fabricated，只是低级别 unverified
    unverified = classify_claim_audit(
        {"verdict": "unverifiable", "retrieval_method": "not_found", "claim": "该方法有效。"}
    )
    assert unverified["warn_kind"] == "unverified"
    assert unverified["blocks_export"] is False

    ok = classify_claim_audit({"verdict": "supported"})
    assert ok["severity"] == "ok"
    assert ok["warn_kind"] == ""
    assert ok["blocks_export"] is False

    partial = classify_claim_audit({"verdict": "partially_supported"})
    assert partial["severity"] == "low"
    assert partial["warn_kind"] == "partial_support"


def test_scan_uncited_assertions():
    draft = (
        "The method proved strong gains on benchmark B.\n"
        "Our results showed a 5% improvement [cite:p1].\n"
        "实验结果证实了该方法的有效性。\n"
        "普通描述句没有动词触发。\n"
    )
    findings = scan_uncited_assertions(draft)
    claims = [item["claim"] for item in findings]
    assert any("proved" in claim for claim in claims)
    assert any("证实了该方法" in claim for claim in claims)
    # 带 [cite:key] 的断言不报
    assert all("[cite:" not in claim for claim in claims)


def test_select_claims_for_audit_prioritizes_high_impact():
    # 普通句不含数字（数字会被判为高影响），用不同 CJK 字区分条目
    lines = [f"这是{chr(0x4E00 + i)}号普通描述的论断内容。" for i in range(30)]
    lines.insert(25, "该方法把准确率提高到 92%。")
    lines.insert(10, "该发现导致了显著性能提升。")
    draft = "\n".join(lines)
    selected = select_claims_for_audit(draft, max_claims=5)
    assert len(selected) <= 5
    assert "该方法把准确率提高到 92%。" in selected
    assert "该发现导致了显著性能提升。" in selected
    # 未超上限时全量返回
    small = "第一句足够长的论断内容。\n第二句足够长的论断内容。"
    assert select_claims_for_audit(small, max_claims=5) == extract_claims(small)


def test_run_fact_check_reports_audit_blocks_export():
    async def llm(prompt: str) -> str:
        return json.dumps(
            {
                "verdict": "unsupported",
                "basis": "文献实际未提及该结论",
                "defect_stage": "synthesis_overclaim",
                "retrieval_method": "evidence_found",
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
    assert result["audit"]["high_warn_count"] == 1
    assert result["audit"]["blocks_export"] is True
    finding = result["audit"]["findings"][0]
    assert finding["warn_kind"] == "claim_not_supported"
    assert result["claims"][0]["severity"] == "high"
    assert result["claims"][0]["warn_kind"] == "claim_not_supported"


def test_scan_uncited_assertions_handles_cjk_adjacent_english():
    findings = scan_uncited_assertions("实验shows显著提升。")
    assert findings == [{"claim": "实验shows显著提升。", "trigger": "shows"}]


def test_run_fact_check_keeps_document_order_with_stratified_sampling():
    draft = (
        "普通论断甲内容足够长。\n"
        "普通论断乙内容足够长。\n"
        "普通论断丙内容足够长。\n"
        "该方法把准确率提高到 92%。"
    )
    result = asyncio.run(run_fact_check(draft, max_claims=2))
    claims = [item["claim"] for item in result["claims"]]
    # 选中的是高影响末句 + 一个哨兵，但结果按文档顺序排列
    assert claims == ["普通论断甲内容足够长。", "该方法把准确率提高到 92%。"]
