"""Integrity Gate 7 模式检查器单元测试（严格 JSON 判定 + 引用接地）。"""

import pytest

from backend.research_pipeline.integrity_modes import (
    FAILURE_MODE_DESCRIPTIONS,
    FAILURE_MODE_PROMPTS,
    FailureMode,
    ModeVerdict,
    build_prompt,
    check_citation_grounding,
    check_single_mode,
    extract_cite_keys,
    parse_verdict,
    parse_verdict_detail,
    run_all_modes,
)

PAPER = "本文提出方法 X，在数据集 D 上取得 92% 准确率 [cite:p1]。"


def _json(verdict: str, reasoning: str = "依据") -> str:
    return f'{{"verdict": "{verdict}", "reasoning": "{reasoning}"}}'


async def _pass_judge(prompt: str) -> str:
    return _json("PASS")


async def _fail_judge(prompt: str) -> str:
    return _json("FAIL")


async def _suspected_judge(prompt: str) -> str:
    return _json("SUSPECTED")


async def _fail_only_m2_judge(prompt: str) -> str:
    return _json("FAIL") if "所有引用" in prompt else _json("PASS")


async def _boom_judge(prompt: str) -> str:
    raise RuntimeError("llm down")


def test_seven_failure_modes_defined():
    assert len(list(FailureMode)) == 7
    assert {m.value for m in FailureMode} == {"M1", "M2", "M3", "M4", "M5", "M6", "M7"}
    for mode in FailureMode:
        assert FAILURE_MODE_DESCRIPTIONS[mode]
        assert FAILURE_MODE_PROMPTS[mode]


def test_build_prompt_includes_paper_and_json_protocol():
    prompt = build_prompt(FailureMode.M2, PAPER)
    assert PAPER in prompt
    assert "引用" in prompt
    assert '"verdict"' in prompt


def test_build_prompt_unknown_mode_raises():
    with pytest.raises(ValueError, match="未知失败模式"):
        build_prompt("M99", PAPER)


def test_parse_verdict_accepts_strict_json():
    assert parse_verdict(_json("PASS")) == ModeVerdict.PASS
    assert parse_verdict(_json("fail")) == ModeVerdict.FAIL
    assert parse_verdict(_json("Suspected")) == ModeVerdict.SUSPECTED


def test_parse_verdict_tolerates_json_fence():
    raw = '```json\n{"verdict": "FAIL", "reasoning": "x"}\n```'
    assert parse_verdict(raw) == ModeVerdict.FAIL


def test_parse_verdict_rejects_prose_substring():
    # 旧行为会把输出里任意 "PASS"/"FAIL" 判成对应 verdict；严格协议下必须 SUSPECTED。
    assert parse_verdict("PASS") == ModeVerdict.SUSPECTED
    assert parse_verdict("Verdict: FAIL") == ModeVerdict.SUSPECTED
    assert parse_verdict("完全无法判断") == ModeVerdict.SUSPECTED
    assert parse_verdict("") == ModeVerdict.SUSPECTED


def test_parse_verdict_detail_returns_reasoning():
    verdict, reasoning = parse_verdict_detail(_json("FAIL", "存在矛盾"))
    assert verdict == ModeVerdict.FAIL
    assert reasoning == "存在矛盾"

    verdict, reasoning = parse_verdict_detail("not json")
    assert verdict == ModeVerdict.SUSPECTED
    assert reasoning.startswith("parse_error: ")


def test_parse_verdict_unknown_verdict_value():
    verdict, reasoning = parse_verdict_detail(_json("MAYBE"))
    assert verdict == ModeVerdict.SUSPECTED
    assert "unknown verdict" in reasoning


def test_extract_cite_keys():
    text = "A [cite:p1] B [cite:p2] C [cite:p1]"
    assert extract_cite_keys(text) == ("p1", "p2")
    assert extract_cite_keys("") == ()


def test_check_citation_grounding():
    grounding = check_citation_grounding(
        "引用 [cite:p1] 与 [cite:ghost]", ("p1", "p2")
    )
    assert grounding["checked"] is True
    assert grounding["paper_count"] == 2
    assert grounding["unknown_keys"] == ["ghost"]


async def test_check_single_mode_without_judge_is_suspected():
    result = await check_single_mode(FailureMode.M1, PAPER)
    assert result.mode == FailureMode.M1
    assert result.verdict == ModeVerdict.SUSPECTED
    assert "人工审核" in result.reasoning


async def test_check_single_mode_uses_judge():
    result = await check_single_mode(
        FailureMode.M3, PAPER, lambda prompt: _fail_judge(prompt)
    )
    assert result.verdict == ModeVerdict.FAIL
    assert "依据" in result.reasoning


async def test_check_single_mode_degrades_on_llm_failure():
    result = await check_single_mode(FailureMode.M2, PAPER, _boom_judge)
    assert result.verdict == ModeVerdict.SUSPECTED
    assert "调用失败" in result.reasoning


async def test_run_all_modes_all_pass():
    report = await run_all_modes(
        PAPER, stage="pre_integrity", llm_judge=_pass_judge
    )
    assert len(report.results) == 7
    assert report.passed
    assert not report.has_suspected
    assert report.failures == []
    assert report.suspected == []
    assert report.grounding is None  # 未提供 paper_keys → 跳过接地


async def test_run_all_modes_detects_failure():
    report = await run_all_modes(
        PAPER, stage="pre_integrity", llm_judge=_fail_only_m2_judge
    )
    assert not report.passed
    assert len(report.failures) == 1
    assert report.failures[0].mode == FailureMode.M2


async def test_run_all_modes_suspected_does_not_block():
    report = await run_all_modes(PAPER, llm_judge=_suspected_judge)
    assert report.passed
    assert report.has_suspected
    assert len(report.suspected) == 7


async def test_run_all_modes_without_judge():
    report = await run_all_modes(PAPER)
    assert len(report.results) == 7
    assert report.passed


async def test_run_all_modes_grounding_blocks_unknown_citations():
    report = await run_all_modes(
        "正文 [cite:ghost]", llm_judge=_pass_judge, paper_keys=("p1", "p2")
    )
    assert report.grounding is not None
    assert report.grounding["unknown_keys"] == ["ghost"]
    assert not report.passed
    assert report.to_dict()["grounding"]["unknown_keys"] == ["ghost"]


async def test_run_all_modes_grounding_ok_allows_pass():
    report = await run_all_modes(
        "正文 [cite:p1]", llm_judge=_pass_judge, paper_keys=("p1", "p2")
    )
    assert report.grounding["checked"] is True
    assert report.grounding["paper_count"] == 2
    assert report.passed
