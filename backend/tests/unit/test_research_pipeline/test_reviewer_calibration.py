"""审稿面板校准（gold set）：纯函数 / 路由 / benchmark 第 10 类测试。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.peer_review.calibration import (
    CALIBRATION_FNR_THRESHOLD,
    CALIBRATION_FPR_THRESHOLD,
    MAX_CASES,
    bootstrap_decision_profile_intervals,
    calibration_status,
    compute_decision_error_profile,
    decision_direction,
    normalize_gold_cases,
    run_calibration,
)
from backend.peer_review.models import ReviewDecision
from backend.peer_review.router import create_peer_review_router
from backend.research_pipeline.benchmark import run_benchmark

pytestmark = pytest.mark.unit

BASE = "/api/v1/peer-review"

DEC = ReviewDecision


def _pairs(*items):
    return [(DEC(gold), DEC(pred)) for gold, pred in items]


def test_profile_perfect_agreement():
    profile = compute_decision_error_profile(
        _pairs(
            ("accept", "accept"),
            ("minor", "minor"),
            ("major", "major"),
            ("reject", "reject"),
        )
    )
    assert profile.n == 4
    assert profile.exact_agreement == 4
    assert profile.exact_agreement_rate == 1.0
    assert profile.acceptable_gold_n == 2
    assert profile.reject_gold_n == 2
    assert profile.sensitivity == 1.0
    assert profile.specificity == 1.0
    assert profile.fnr == 0.0
    assert profile.fpr == 0.0
    assert profile.balanced_accuracy == 1.0
    assert profile.passed is True
    assert profile.missing_sides == ()
    assert profile.minor_major_boundary == {
        "minor_kept": 1,
        "minor_crossed": 0,
        "major_crossed": 0,
        "major_kept": 1,
    }
    assert profile.thresholds == {
        "fnr": CALIBRATION_FNR_THRESHOLD,
        "fpr": CALIBRATION_FPR_THRESHOLD,
    }


def test_profile_over_harsh_and_lenient_errors():
    profile = compute_decision_error_profile(
        _pairs(
            ("minor", "major"),  # acceptable gold → reject side：过严
            ("accept", "minor"),  # acceptable gold → acceptable：正确
            ("reject", "minor"),  # reject gold → acceptable：过宽
            ("major", "accept"),  # reject gold → acceptable：过宽
        )
    )
    assert profile.acceptable_gold_n == 2
    assert profile.reject_gold_n == 2
    assert profile.sensitivity == 0.5
    assert profile.specificity == 0.0
    assert profile.fnr == 0.5
    assert profile.fpr == 1.0
    assert profile.balanced_accuracy == 0.25
    assert profile.exact_agreement == 0
    assert profile.passed is False
    assert profile.minor_major_boundary == {
        "minor_kept": 0,
        "minor_crossed": 1,
        "major_crossed": 1,
        "major_kept": 0,
    }


def test_profile_missing_side_not_computable():
    only_acceptable = compute_decision_error_profile(
        _pairs(("accept", "accept"), ("minor", "minor"))
    )
    assert only_acceptable.fnr == 0.0
    assert only_acceptable.fpr is None
    assert only_acceptable.specificity is None
    assert only_acceptable.balanced_accuracy is None
    assert only_acceptable.passed is None
    assert only_acceptable.missing_sides == ("reject",)
    assert only_acceptable.minor_major_boundary is None

    only_reject = compute_decision_error_profile(_pairs(("reject", "reject")))
    assert only_reject.fnr is None
    assert only_reject.fpr == 0.0
    assert only_reject.sensitivity is None
    assert only_reject.balanced_accuracy is None
    assert only_reject.passed is None
    assert only_reject.missing_sides == ("acceptable",)


def test_threshold_is_strict_less_than():
    # FNR = 3/20 = 0.15 恰好等于阈值 → 未通过；FNR = 2/20 = 0.10 → 通过
    harsh = _pairs(*([("minor", "major")] * 3 + [("minor", "minor")] * 17))
    reject_ok = _pairs(*([("reject", "reject")] * 10))
    at_threshold = compute_decision_error_profile(harsh + reject_ok)
    assert at_threshold.fnr == 0.15
    assert at_threshold.fpr == 0.0
    assert at_threshold.passed is False

    below = _pairs(
        *(
            [("minor", "major")] * 2
            + [("minor", "minor")] * 18
            + [("reject", "reject")] * 10
        )
    )
    profile_below = compute_decision_error_profile(below)
    assert profile_below.fnr == 0.1
    assert profile_below.passed is True

    # FPR = 1/10 = 0.10 恰好等于阈值 → 未通过
    lenient = _pairs(*([("reject", "accept")] * 1 + [("reject", "reject")] * 9))
    acceptable_ok = _pairs(*([("accept", "accept")] * 20))
    profile_fpr = compute_decision_error_profile(lenient + acceptable_ok)
    assert profile_fpr.fpr == 0.1
    assert profile_fpr.fnr == 0.0
    assert profile_fpr.passed is False


def test_decision_direction():
    assert decision_direction(DEC.MINOR, DEC.MINOR) == "exact"
    assert decision_direction(DEC.MAJOR, DEC.MINOR) == "lenient"
    assert decision_direction(DEC.ACCEPT, DEC.MINOR) == "harsh"
    assert decision_direction(DEC.ACCEPT, DEC.REJECT) == "harsh"
    assert decision_direction(DEC.REJECT, DEC.MAJOR) == "lenient"


def test_normalize_gold_cases_valid_and_invalid():
    cases = normalize_gold_cases(
        [
            {
                "paper_title": " 标题 ",
                "paper_content": " 正文内容 ",
                "expected_decision": "MINOR",
            }
        ]
    )
    assert len(cases) == 1
    assert cases[0].index == 0
    assert cases[0].paper_title == "标题"
    assert cases[0].paper_content == "正文内容"
    assert cases[0].expected == DEC.MINOR

    with pytest.raises(ValueError, match="不能为空"):
        normalize_gold_cases([])
    with pytest.raises(ValueError, match="不能为空"):
        normalize_gold_cases([{"paper_content": "  ", "expected_decision": "minor"}])
    with pytest.raises(ValueError, match="非法"):
        normalize_gold_cases(
            [{"paper_content": "x", "expected_decision": "borderline"}]
        )
    with pytest.raises(ValueError, match="对象"):
        normalize_gold_cases(["not-a-dict"])
    too_many = [
        {"paper_content": "x", "expected_decision": "minor"}
        for _ in range(MAX_CASES + 1)
    ]
    with pytest.raises(ValueError, match="过多"):
        normalize_gold_cases(too_many)


@pytest.mark.asyncio()
async def test_run_calibration_passes_only_title_and_content():
    seen = []

    async def review(title, content):
        seen.append((title, content))
        return DEC.MINOR if "甲" in content else DEC.REJECT

    cases = normalize_gold_cases(
        [
            {"paper_title": "T1", "paper_content": "稿件甲", "expected_decision": "minor"},
            {"paper_title": "T2", "paper_content": "稿件乙", "expected_decision": "reject"},
        ]
    )
    result = await run_calibration(cases, review)
    # 金标隔离：review_fn 只收到标题与稿件，不接收 gold 标签
    assert seen == [("T1", "稿件甲"), ("T2", "稿件乙")]
    assert result["n"] == 2
    assert [item["direction"] for item in result["cases"]] == ["exact", "exact"]
    assert result["cases"][0] == {
        "index": 0,
        "paper_title": "T1",
        "expected": "minor",
        "predicted": "minor",
        "direction": "exact",
        "replicates": ["minor"],
        "replicate_agreement": True,
    }
    assert result["metrics"]["fnr"] == 0.0
    assert result["metrics"]["fpr"] == 0.0
    assert result["metrics"]["passed"] is True
    assert result["generated_at"]


_MARKERS = (
    ("PRED_ACCEPT", "accept"),
    ("PRED_MINOR", "minor"),
    ("PRED_MAJOR", "major"),
    ("PRED_REJECT", "reject"),
)


def _make_llm():
    async def llm(prompt: str) -> str:
        for token, decision in _MARKERS:
            if token in prompt:
                return (
                    f"SUMMARY: 评估 {token}\n"
                    f"DECISION: {decision}\n"
                    "RATIONALE: 测试决策\n"
                )
        return "SUMMARY: 无明确意见"

    return llm


def _client(llm_provider):
    app = FastAPI()
    app.include_router(create_peer_review_router(llm_provider=llm_provider))
    return TestClient(app)


def test_calibrate_endpoint_computes_metrics():
    llm = _make_llm()
    client = _client(lambda: llm)
    resp = client.post(
        f"{BASE}/calibrate",
        json={
            "venue": "NeurIPS",
            "cases": [
                {
                    "paper_title": "A",
                    "paper_content": "稿件 PRED_MINOR 内容",
                    "expected_decision": "minor",
                },
                {
                    "paper_title": "B",
                    "paper_content": "稿件 PRED_ACCEPT 内容",
                    "expected_decision": "reject",
                },
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["n"] == 2
    assert data["venue"] == "NeurIPS"
    assert [item["predicted"] for item in data["cases"]] == ["minor", "accept"]
    assert [item["direction"] for item in data["cases"]] == ["exact", "lenient"]
    metrics = data["metrics"]
    assert metrics["acceptable_gold_n"] == 1
    assert metrics["reject_gold_n"] == 1
    assert metrics["fnr"] == 0.0
    assert metrics["fpr"] == 1.0
    assert metrics["balanced_accuracy"] == 0.5
    assert metrics["exact_agreement"] == 1
    assert metrics["passed"] is False
    assert metrics["missing_sides"] == []
    assert metrics["thresholds"] == {
        "fnr": CALIBRATION_FNR_THRESHOLD,
        "fpr": CALIBRATION_FPR_THRESHOLD,
    }
    assert data["generated_at"]


def test_calibrate_endpoint_validation_errors():
    client = _client(_make_llm)
    assert client.post(f"{BASE}/calibrate", json={"cases": []}).status_code == 400
    resp = client.post(
        f"{BASE}/calibrate",
        json={"cases": [{"paper_content": "x", "expected_decision": "borderline"}]},
    )
    assert resp.status_code == 400
    resp = client.post(
        f"{BASE}/calibrate",
        json={"cases": [{"paper_content": "  ", "expected_decision": "minor"}]},
    )
    assert resp.status_code == 400
    too_many = [
        {"paper_content": "x", "expected_decision": "minor"}
        for _ in range(MAX_CASES + 1)
    ]
    resp = client.post(f"{BASE}/calibrate", json={"cases": too_many})
    assert resp.status_code == 400


def test_calibrate_endpoint_llm_unavailable_returns_503():
    def broken():
        raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")

    client = _client(broken)
    resp = client.post(
        f"{BASE}/calibrate",
        json={"cases": [{"paper_content": "x", "expected_decision": "minor"}]},
    )
    assert resp.status_code == 503


def test_benchmark_reviewer_calibration_cases_pass():
    report = run_benchmark()
    gates = report.gates()
    assert "reviewer_calibration" in gates
    assert gates["reviewer_calibration"]["total"] >= 4
    assert gates["reviewer_calibration"]["accuracy"] == 1.0
    assert report.failed == 0


def test_balanced_accuracy_uses_raw_ratios():
    # 可接受侧 2/3 正确、拒稿侧 1/2 正确 → 真值 (2/3 + 1/2)/2 = 0.5833…，
    # 若先舍入各项再平均会得到 0.5834。
    pairs = _pairs(
        ("accept", "accept"),
        ("minor", "minor"),
        ("minor", "major"),
        ("reject", "reject"),
        ("major", "accept"),
    )
    profile = compute_decision_error_profile(pairs)
    assert profile.sensitivity == 0.6667
    assert profile.specificity == 0.5
    assert profile.balanced_accuracy == 0.5833
    assert profile.fnr == 0.3333
    assert profile.fpr == 0.5


def test_threshold_uses_raw_ratio_not_rounded():
    # 151/1007 ≈ 0.14995 < 0.15（原始比率通过），但显示为 0.15。
    pairs = _pairs(
        *(
            [("minor", "major")] * 151
            + [("minor", "minor")] * 856
            + [("reject", "reject")] * 10
        )
    )
    profile = compute_decision_error_profile(pairs)
    assert profile.fnr == 0.15
    assert profile.fpr == 0.0
    assert profile.passed is True


def test_calibrate_validates_cases_before_llm():
    def broken():
        raise HTTPException(status_code=503, detail="未配置可用的 LLM 模型")

    client = _client(broken)
    resp = client.post(f"{BASE}/calibrate", json={"cases": []})
    assert resp.status_code == 400


def test_calibrate_endpoint_returns_502_when_reviewers_fail():
    async def boom(prompt: str) -> str:
        raise RuntimeError("upstream 500")

    client = _client(lambda: boom)
    resp = client.post(
        f"{BASE}/calibrate",
        json={"cases": [{"paper_content": "稿件正文", "expected_decision": "reject"}]},
    )
    assert resp.status_code == 502
    detail = resp.json()["detail"]
    assert "审稿校准失败" in detail
    assert "审稿人调用失败" in detail


def test_calibrate_endpoint_returns_502_when_synthesizer_fails():
    async def flaky(prompt: str) -> str:
        if "责任编辑" in prompt:
            raise RuntimeError("synth down")
        return "SUMMARY: 无明确意见"

    client = _client(lambda: flaky)
    resp = client.post(
        f"{BASE}/calibrate",
        json={"cases": [{"paper_content": "稿件正文", "expected_decision": "minor"}]},
    )
    assert resp.status_code == 502
    assert "编辑综合调用失败" in resp.json()["detail"]


@pytest.mark.asyncio()
async def test_run_calibration_replicates_majority_vote():
    sequences = {
        "甲": [DEC.MINOR, DEC.MAJOR, DEC.MINOR],
        "乙": [DEC.ACCEPT, DEC.MAJOR],
    }
    counters = {"甲": 0, "乙": 0}

    async def review(title, content):
        key = "甲" if "甲" in content else "乙"
        value = sequences[key][counters[key] % len(sequences[key])]
        counters[key] += 1
        return value

    cases = normalize_gold_cases(
        [
            {"paper_title": "T1", "paper_content": "稿件甲", "expected_decision": "minor"},
            {"paper_title": "T2", "paper_content": "稿件乙", "expected_decision": "major"},
        ]
    )
    result = await run_calibration(cases, review, replicates=2)
    assert result["replicates"] == 2
    # 甲：minor + major 平票 → 更严 major
    assert result["cases"][0]["predicted"] == "major"
    assert result["cases"][0]["replicates"] == ["minor", "major"]
    assert result["cases"][0]["replicate_agreement"] is False
    # 乙：accept + major 平票 → 更严 major
    assert result["cases"][1]["predicted"] == "major"
    assert result["replicate_agreement_rate"] == 0.0


def test_calibration_status_thresholds():
    assert calibration_status(2, 3, has_both_sides=True) == "not_calibrated"
    assert calibration_status(3, 1, has_both_sides=True) == "directional"
    assert calibration_status(5, 1, has_both_sides=True) == "directional"
    assert calibration_status(5, 3, has_both_sides=False) == "directional"
    assert calibration_status(5, 3, has_both_sides=True) == "profile_measured"


def test_bootstrap_intervals_deterministic_and_shaped():
    pairs = _pairs(
        ("accept", "accept"),
        ("minor", "minor"),
        ("minor", "major"),
        ("major", "major"),
        ("reject", "reject"),
        ("reject", "major"),
    )
    first = bootstrap_decision_profile_intervals(pairs, samples=200, seed=7)
    second = bootstrap_decision_profile_intervals(pairs, samples=200, seed=7)
    assert first == second
    assert first["samples"] == 200
    for key in ("fnr", "fpr", "balanced_accuracy"):
        interval = first[key]
        assert interval is not None
        assert len(interval) == 2
        assert interval[0] <= interval[1]
    # 样本数为 0 → 全 None
    empty = bootstrap_decision_profile_intervals(pairs, samples=0)
    assert empty["fnr"] is None


def test_calibrate_endpoint_validates_replicates_and_bootstrap():
    async def llm(prompt: str) -> str:
        return "SUMMARY: ok"

    client = _client(lambda: llm)
    body = {"cases": [{"paper_content": "稿件正文", "expected_decision": "minor"}]}
    resp = client.post(f"{BASE}/calibrate", json={**body, "replicates": 9})
    assert resp.status_code == 400
    assert "replicates" in resp.json()["detail"]
    resp = client.post(f"{BASE}/calibrate", json={**body, "bootstrap_samples": -1})
    assert resp.status_code == 400
    assert "bootstrap_samples" in resp.json()["detail"]


@pytest.mark.asyncio()
async def test_single_replicate_agreement_rate_is_none():
    async def review(title, content):
        return DEC.MINOR

    cases = normalize_gold_cases(
        [{"paper_title": "T", "paper_content": "稿件", "expected_decision": "minor"}]
    )
    result = await run_calibration(cases, review)
    assert result["replicate_agreement_rate"] is None


def test_calibrate_endpoint_rejects_total_run_budget():
    async def llm(prompt: str) -> str:
        return "SUMMARY: ok"

    client = _client(lambda: llm)
    cases = [
        {"paper_content": f"稿件{i}", "expected_decision": "minor"} for i in range(20)
    ]
    resp = client.post(
        f"{BASE}/calibrate", json={"cases": cases, "replicates": 5}
    )
    assert resp.status_code == 400
    assert "上限" in resp.json()["detail"]
