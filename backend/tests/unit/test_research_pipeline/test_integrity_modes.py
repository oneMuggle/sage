"""Integrity Gate 7 模式检查器单元测试（严格 JSON 判定 + 引用接地 + override 门控）。"""

import pytest

from backend.research_pipeline.integrity_modes import (
    FAILURE_MODE_DESCRIPTIONS,
    FAILURE_MODE_PROMPTS,
    INSUFFICIENT_BLOCKING_MODES,
    PRE_FLAG_ONLY_MODES,
    FailureMode,
    ModeCheckResult,
    ModeVerdict,
    OverrideAction,
    apply_override,
    build_prompt,
    check_citation_grounding,
    check_single_mode,
    extract_cite_keys,
    is_blocking,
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


async def _insufficient_judge(prompt: str) -> str:
    return _json("INSUFFICIENT_EVIDENCE")


async def _fail_only_m2_judge(prompt: str) -> str:
    return _json("FAIL") if "所有引用" in prompt else _json("PASS")


async def _suspected_only_m4_judge(prompt: str) -> str:
    # M4 prompt 含「捷径」关键词（见 FAILURE_MODE_PROMPTS）。
    return _json("SUSPECTED") if "捷径" in prompt else _json("PASS")


def _marked_judge(verdict: str, markers: tuple):
    """按 prompt 特征词返回指定 verdict，其余 PASS。"""

    async def judge(prompt: str) -> str:
        if any(marker in prompt for marker in markers):
            return _json(verdict)
        return _json("PASS")

    return judge


_MODE_MARKERS = {
    "M1": ("方法实现描述",),
    "M2": ("所有引用",),
    "M3": ("报告的实验结果",),
    "M4": ("捷径",),
    "M5": ("将 bug 包装为洞察",),
    "M6": ("方法描述，检查是否可复现",),
    "M7": ("框架锁定",),
}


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


async def test_run_all_modes_suspected_blocks_until_overridden():
    report = await run_all_modes(PAPER, llm_judge=_suspected_judge)
    assert report.has_suspected
    assert len(report.suspected) == 7
    # pre 阶段：SUSPECTED 阻塞（M4 仅 flag）→ 不视为通过，需逐条裁定
    assert report.passed is False
    pending_modes = {r.mode.value for r in report.pending_items}
    assert pending_modes == {"M1", "M2", "M3", "M5", "M6", "M7"}
    # 逐条 override_with_reason 清除后整体通过
    updated = report
    for mode in pending_modes:
        updated = apply_override(updated, mode, OverrideAction.OVERRIDE_WITH_REASON, "已人工复核")
    assert updated.passed is True
    assert updated.pending_items == []
    assert len(updated.overrides) == len(pending_modes)


async def test_run_all_modes_without_judge_needs_override():
    report = await run_all_modes(PAPER)
    assert len(report.results) == 7
    # 无 LLM → 全部 SUSPECTED → 不静默通过
    assert report.passed is False
    assert len(report.pending_items) == 6


async def test_pre_integrity_m4_suspected_is_flag_only():
    report = await run_all_modes(
        PAPER, stage="pre_integrity", llm_judge=_suspected_only_m4_judge
    )
    assert report.strict is False
    assert [r.mode for r in report.pending_items] == []
    assert report.passed is True
    assert FailureMode.M4.value in PRE_FLAG_ONLY_MODES


async def test_post_integrity_is_zero_tolerance():
    report = await run_all_modes(
        PAPER, stage="post_integrity", llm_judge=_suspected_only_m4_judge
    )
    assert report.strict is True
    # post 零容忍：M4 的 SUSPECTED 也阻塞
    assert [r.mode for r in report.pending_items] == [FailureMode.M4]
    assert report.passed is False


async def test_parse_verdict_accepts_insufficient_evidence():
    assert (
        parse_verdict(_json("INSUFFICIENT_EVIDENCE"))
        == ModeVerdict.INSUFFICIENT_EVIDENCE
    )


async def test_insufficient_evidence_blocks_key_modes_only():
    judge = _marked_judge("INSUFFICIENT_EVIDENCE", _MODE_MARKERS["M1"])
    report = await run_all_modes(PAPER, llm_judge=judge)
    assert report.passed is False
    assert [r.mode.value for r in report.pending_items] == ["M1"]
    assert FailureMode.M1.value in INSUFFICIENT_BLOCKING_MODES

    # M2 的 INSUFFICIENT 仅提示（pre 阶段不阻塞）
    judge_m2 = _marked_judge("INSUFFICIENT_EVIDENCE", _MODE_MARKERS["M2"])
    report_m2 = await run_all_modes(PAPER, llm_judge=judge_m2)
    assert report_m2.pending_items == []
    assert report_m2.passed is True
    assert FailureMode.M2.value not in INSUFFICIENT_BLOCKING_MODES


async def test_accept_insufficient_only_for_insufficient_verdicts():
    judge = _marked_judge("INSUFFICIENT_EVIDENCE", _MODE_MARKERS["M3"])
    report = await run_all_modes(PAPER, llm_judge=judge)
    with pytest.raises(ValueError, match="accept_insufficient"):
        apply_override(report, "M1", OverrideAction.ACCEPT_INSUFFICIENT, "理由")
    updated = apply_override(report, "M3", OverrideAction.ACCEPT_INSUFFICIENT, "已提供日志")
    assert updated.passed is True


async def test_override_requires_reason_and_rejects_fail():
    report = await run_all_modes(PAPER, llm_judge=_suspected_judge)
    with pytest.raises(ValueError, match="理由"):
        apply_override(report, "M1", OverrideAction.OVERRIDE_WITH_REASON, "  ")
    failed = await run_all_modes(PAPER, llm_judge=_fail_only_m2_judge)
    with pytest.raises(ValueError, match="FAIL"):
        apply_override(failed, "M2", OverrideAction.OVERRIDE_WITH_REASON, "理由")
    with pytest.raises(ValueError, match="未知处置动作"):
        apply_override(report, "M1", "bogus", "理由")
    with pytest.raises(ValueError, match="未知失败模式"):
        apply_override(report, "M99", OverrideAction.FIX)


async def test_fix_action_allowed_on_fail_and_does_not_clear():
    failed = await run_all_modes(PAPER, llm_judge=_fail_only_m2_judge)
    updated = apply_override(failed, "M2", OverrideAction.FIX, "")
    assert updated.passed is False
    assert [r.mode.value for r in updated.failures] == ["M2"]


async def test_fix_action_does_not_clear_and_latest_override_wins():
    report = await run_all_modes(PAPER, llm_judge=_suspected_judge)
    updated = apply_override(report, "M1", OverrideAction.OVERRIDE_WITH_REASON, "复核")
    assert "M1" not in {r.mode.value for r in updated.pending_items}
    # 改判 fix：最新一条生效 → M1 重新回到待裁定
    updated = apply_override(updated, "M1", OverrideAction.FIX, "")
    assert "M1" in {r.mode.value for r in updated.pending_items}
    assert updated.passed is False


def test_is_blocking_rules():
    pass_result = ModeCheckResult(FailureMode.M1, ModeVerdict.PASS, "")
    suspected = ModeCheckResult(FailureMode.M1, ModeVerdict.SUSPECTED, "")
    m4_suspected = ModeCheckResult(FailureMode.M4, ModeVerdict.SUSPECTED, "")
    insufficient_m1 = ModeCheckResult(
        FailureMode.M1, ModeVerdict.INSUFFICIENT_EVIDENCE, ""
    )
    insufficient_m2 = ModeCheckResult(
        FailureMode.M2, ModeVerdict.INSUFFICIENT_EVIDENCE, ""
    )
    assert is_blocking(pass_result, strict=False) is False
    assert is_blocking(suspected, strict=False) is True
    assert is_blocking(m4_suspected, strict=False) is False
    assert is_blocking(m4_suspected, strict=True) is True
    assert is_blocking(insufficient_m1, strict=False) is True
    assert is_blocking(insufficient_m2, strict=False) is False
    assert is_blocking(insufficient_m2, strict=True) is True


async def test_report_to_dict_exposes_override_fields():
    report = await run_all_modes(PAPER, llm_judge=_suspected_judge)
    data = report.to_dict()
    assert data["report_id"]
    assert data["strict"] is False
    assert data["pending_count"] == 6
    assert data["insufficient_count"] == 0
    assert data["overrides"] == []
    summary = report.audit_summary()
    assert set(summary["pending_modes"]) == {"M1", "M2", "M3", "M5", "M6", "M7"}
    assert summary["passed"] is False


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
