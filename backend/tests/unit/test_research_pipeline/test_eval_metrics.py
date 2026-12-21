# backend/tests/unit/test_research_pipeline/test_eval_metrics.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""测量信封 + citation F1 + SxS 成对评测测试。"""
from __future__ import annotations

import asyncio

from backend.research_pipeline.measurement import (
    STATUS_MEASURED,
    STATUS_NOT_RUN,
    build_envelope,
    not_run_envelope,
    recompute_agreement,
    rubric_sha256,
    validate_envelope,
)
from backend.research_pipeline.sxs_eval import (
    aggregate_sxs,
    build_sxs_messages,
    parse_sxs_verdict,
    run_sxs_pair,
)
from backend.research_writing.citation_metrics import (
    citation_f1,
    citation_f1_from_text,
)

# ── measurement ──────────────────────────────────────────────


def _judge_results():
    return [
        {"case_id": "c1", "judge_family": "fam-a", "replicate": 1, "verdict": "pass"},
        {"case_id": "c1", "judge_family": "fam-a", "replicate": 2, "verdict": "pass"},
        {"case_id": "c1", "judge_family": "fam-b", "replicate": 1, "verdict": "fail"},
        {"case_id": "c1", "judge_family": "fam-b", "replicate": 2, "verdict": "pass"},
    ]


def test_build_envelope_measured_and_valid() -> None:
    env = build_envelope("exp-1", "rubric text", _judge_results())
    assert env["status"] == STATUS_MEASURED
    assert env["rubric_sha256"] == rubric_sha256("rubric text")
    assert env["judge_families"] == ["fam-a", "fam-b"]
    assert env["replicates"] == 2
    # fam-a 两 replicate 一致；fam-b 不一致 → 1/2 = 0.5
    assert env["agreement"] == 0.5
    assert env["adjudicated"] is None
    result = validate_envelope(env)
    assert result == {"valid": True, "errors": []}


def test_build_envelope_empty_results_is_not_run() -> None:
    env = build_envelope("exp-2", "rubric", [])
    assert env["status"] == STATUS_NOT_RUN
    assert env["reason"] == "no_judge_results"
    assert validate_envelope(env)["valid"] is True


def test_not_run_envelope_requires_reason() -> None:
    env = not_run_envelope("exp-3", "llm_not_configured")
    assert env["status"] == STATUS_NOT_RUN
    assert validate_envelope(env)["valid"] is True
    bad = dict(env, reason="")
    assert validate_envelope(bad) == {
        "valid": False,
        "errors": ["not_run_missing_reason"],
    }


def test_validate_envelope_catches_tampered_agreement() -> None:
    env = build_envelope("exp-4", "r", _judge_results())
    tampered = dict(env, agreement=0.99)
    result = validate_envelope(tampered)
    assert result["valid"] is False
    assert "agreement_mismatch" in result["errors"]


def test_validate_envelope_requires_two_families_and_replicates() -> None:
    one_family = [
        {"case_id": "c1", "judge_family": "fam-a", "replicate": 1, "verdict": "pass"},
        {"case_id": "c1", "judge_family": "fam-a", "replicate": 2, "verdict": "pass"},
    ]
    env = build_envelope("exp-5", "r", one_family)
    assert "too_few_judge_families" in validate_envelope(env)["errors"]

    one_rep = [
        {"case_id": "c1", "judge_family": "fam-a", "replicate": 1, "verdict": "pass"},
        {"case_id": "c1", "judge_family": "fam-b", "replicate": 1, "verdict": "pass"},
    ]
    env2 = build_envelope("exp-6", "r", one_rep)
    assert "too_few_replicates" in validate_envelope(env2)["errors"]


def test_validate_envelope_rejects_bad_shape() -> None:
    assert validate_envelope(None)["valid"] is False
    assert validate_envelope({"status": "weird"})["errors"] == ["unknown_status"]
    env = build_envelope("exp-7", "r", _judge_results())
    bad = dict(env, rubric_sha256="not-hex")
    assert "bad_rubric_sha256" in validate_envelope(bad)["errors"]
    no_adj = {k: v for k, v in env.items() if k != "adjudicated"}
    assert "missing_adjudicated_key" in validate_envelope(no_adj)["errors"]


def test_recompute_agreement_none_for_empty() -> None:
    assert recompute_agreement([]) is None


# ── citation_f1 ──────────────────────────────────────────────


def test_citation_f1_perfect_and_partial() -> None:
    perfect = citation_f1(["p1", "p2"], ["p1", "p2"], p0_keys=["p1"])
    assert perfect["precision"] == 1.0
    assert perfect["recall"] == 1.0
    assert perfect["f1"] == 1.0
    assert perfect["missing_p0"] == []
    assert perfect["p0_recall"] == 1.0

    partial = citation_f1(["p1", "extra"], ["p1", "p2"], p0_keys=["p2"])
    assert partial["precision"] == 0.5
    assert partial["recall"] == 0.5
    assert partial["f1"] == 0.5
    assert partial["missing_p0"] == ["p2"]
    assert partial["p0_recall"] == 0.0


def test_citation_f1_empty_cases() -> None:
    assert citation_f1([], ["p1"])["f1"] == 0.0
    none = citation_f1([], [])
    assert none["f1"] == 0.0
    assert none["p0_recall"] == 1.0  # p0 为空不虚报惩罚


def test_citation_f1_from_text_extracts_cite_keys() -> None:
    text = "结果 [cite:p1]，方法见 [cite:p2]。"
    result = citation_f1_from_text(text, ["p1", "p2"], p0_keys=["p1"])
    assert result["f1"] == 1.0
    assert result["cited_count"] == 2


# ── sxs_eval ─────────────────────────────────────────────────


def test_build_sxs_messages_swaps_correctly() -> None:
    normal = build_sxs_messages("L", "R", "rubric")
    assert "## 稿件 A\n\nL" in normal[1]["content"]
    assert "## 稿件 B\n\nR" in normal[1]["content"]
    swapped = build_sxs_messages("L", "R", "rubric", swapped=True)
    assert "## 稿件 A\n\nR" in swapped[1]["content"]
    assert "## 稿件 B\n\nL" in swapped[1]["content"]


def test_parse_sxs_verdict_variants() -> None:
    ok = parse_sxs_verdict('```json\n{"winner": "a", "reason": "更严谨"}\n```')
    assert ok == {"winner": "A", "reason": "更严谨", "error": ""}
    tie = parse_sxs_verdict('{"winner": "TIE"}')
    assert tie["winner"] == "tie"
    assert tie["error"] == ""
    bad = parse_sxs_verdict("not json")
    assert bad["winner"] == "tie"
    assert bad["error"].startswith("parse_error")
    invalid = parse_sxs_verdict('{"winner": "C"}')
    assert invalid["winner"] == "tie"
    assert invalid["error"].startswith("invalid_winner")


def test_aggregate_sxs_consistent_and_position_bias() -> None:
    # 正序 A=left；反序 B=left → 两轮都指向 left。
    assert aggregate_sxs("A", "B") == {
        "winner": "left",
        "consistent": True,
        "position_bias": False,
    }
    assert aggregate_sxs("B", "A")["winner"] == "right"
    # 两轮都选标签 A（正序=left、反序=right）→ 位置偏置 → tie。
    bias = aggregate_sxs("A", "A")
    assert bias == {"winner": "tie", "consistent": False, "position_bias": True}
    # 一轮 tie → 整体 tie，无 position_bias。
    assert aggregate_sxs("tie", "B") == {
        "winner": "tie",
        "consistent": False,
        "position_bias": False,
    }


def test_run_sxs_pair_with_fake_judge() -> None:
    async def fair_judge(messages):
        # 内容更「好」的一侧赢：含 "GOOD" 的赢。
        content = messages[1]["content"]
        a_part = content.split("## 稿件 A")[1].split("## 稿件 B")[0]
        return (
            '{"winner": "A", "reason": "x"}'
            if "GOOD" in a_part
            else '{"winner": "B", "reason": "x"}'
        )

    result = asyncio.run(
        run_sxs_pair("GOOD draft", "bad draft", fair_judge, rubric="r")
    )
    assert result["winner"] == "left"
    assert result["consistent"] is True
    assert len(result["rounds"]) == 2

    async def always_a(messages):
        return '{"winner": "A", "reason": "x"}'

    biased = asyncio.run(
        run_sxs_pair("draft l", "draft r", always_a, rubric="r")
    )
    assert biased["winner"] == "tie"
    assert biased["position_bias"] is True


def test_run_sxs_pair_judge_exception_yields_tie() -> None:
    async def broken(messages):
        raise RuntimeError("boom")

    result = asyncio.run(run_sxs_pair("l", "r", broken, rubric="r"))
    assert result["winner"] == "tie"
    assert result["rounds"][0]["error"].startswith("judge_error")
