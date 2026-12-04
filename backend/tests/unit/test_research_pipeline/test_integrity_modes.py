"""Integrity Gate 7 模式检查器单元测试。"""

import pytest

from backend.research_pipeline.integrity_modes import (
    FAILURE_MODE_DESCRIPTIONS,
    FAILURE_MODE_PROMPTS,
    FailureMode,
    IntegrityModesReport,
    ModeVerdict,
    build_prompt,
    check_single_mode,
    parse_verdict,
    run_all_modes,
)

PAPER = "本文提出方法 X，在数据集 D 上取得 92% 准确率。"


async def _pass_judge(prompt: str) -> str:
    return "PASS"


async def _fail_judge(prompt: str) -> str:
    return "FAIL"


async def _suspected_judge(prompt: str) -> str:
    return "SUSPECTED"


async def _fail_only_m2_judge(prompt: str) -> str:
    return "FAIL" if "引用" in prompt else "PASS"


async def _boom_judge(prompt: str) -> str:
    raise RuntimeError("llm down")


def test_seven_failure_modes_defined():
    assert len(list(FailureMode)) == 7
    assert {m.value for m in FailureMode} == {"M1", "M2", "M3", "M4", "M5", "M6", "M7"}
    for mode in FailureMode:
        assert FAILURE_MODE_DESCRIPTIONS[mode]
        assert FAILURE_MODE_PROMPTS[mode]


def test_build_prompt_includes_paper():
    prompt = build_prompt(FailureMode.M2, PAPER)
    assert PAPER in prompt
    assert "引用" in prompt


def test_build_prompt_unknown_mode_raises():
    with pytest.raises(ValueError, match="未知失败模式"):
        build_prompt("M99", PAPER)


def test_parse_verdict_variants():
    assert parse_verdict("PASS") == ModeVerdict.PASS
    assert parse_verdict("fail") == ModeVerdict.FAIL
    assert parse_verdict("判定：SUSPECTED") == ModeVerdict.SUSPECTED
    assert parse_verdict("Verdict: FAIL") == ModeVerdict.FAIL


def test_parse_verdict_defaults_to_suspected():
    assert parse_verdict("完全无法判断") == ModeVerdict.SUSPECTED
    assert parse_verdict("") == ModeVerdict.SUSPECTED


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
    assert "FAIL" in result.reasoning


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


async def test_run_all_modes_detects_failure():
    report = await run_all_modes(PAPER, stage="pre_integrity", llm_judge=_fail_only_m2_judge)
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
    assert report.has_suspected


async def test_run_all_modes_tolerates_partial_llm_failure():
    report = await run_all_modes(
        PAPER, stage="pre_integrity", llm_judge=_boom_judge
    )
    assert report.passed
    assert report.has_suspected
    assert len(report.suspected) == 7


def test_report_to_dict():
    report = IntegrityModesReport(stage="post_integrity")
    data = report.to_dict()
    assert data["stage"] == "post_integrity"
    assert data["passed"] is True
    assert data["failure_count"] == 0


async def test_report_to_dict_with_results():
    report = await run_all_modes(
        PAPER, stage="post_integrity", llm_judge=_pass_judge
    )
    data = report.to_dict()
    assert len(data["results"]) == 7


def test_empty_report_passes():
    report = IntegrityModesReport()
    assert report.passed
    assert not report.has_suspected
