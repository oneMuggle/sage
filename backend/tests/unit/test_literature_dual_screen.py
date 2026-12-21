"""PRISMA 双人盲筛 QC（dual_screen.py）纯函数测试。"""

from __future__ import annotations

import pytest

from backend.literature.dual_screen import (
    agreement_metrics,
    apply_dual_overrides,
    build_dual_report,
    merge_dual_decisions,
    near_miss_items,
    normalize_decisions,
    select_qc_sample,
)
from backend.literature.models import PaperRecord
from backend.literature.screening import OverrideDecision, ScreeningCriteria


def _paper(key: str, title: str, abstract: str = "") -> PaperRecord:
    return PaperRecord(paper_key=key, title=title, abstract=abstract)


def test_normalize_decisions_accepts_mapping_and_list():
    from_map = normalize_decisions({"p1": "include", "p2": "exclude"})
    assert from_map["p1"]["decision"] == "include"
    from_list = normalize_decisions(
        [{"paper_key": "p1", "decision": "include", "why": "相关"}]
    )
    assert from_list["p1"] == {"decision": "include", "reason": "相关"}
    with pytest.raises(ValueError, match="非法筛选决策"):
        normalize_decisions([{"paper_key": "p1", "decision": "maybe"}])


def test_merge_dual_decisions_agree_disagree_missing():
    papers = [
        _paper("p1", "A"),
        _paper("p2", "B"),
        _paper("p3", "C"),
        _paper("p4", "D"),
    ]
    decisions_a = normalize_decisions(
        [
            {"paper_key": "p1", "decision": "include", "reason": "in_scope"},
            {"paper_key": "p2", "decision": "include"},
            {"paper_key": "p3", "decision": "exclude", "reason": "out_of_scope"},
            {"paper_key": "p4", "decision": "include"},
        ]
    )
    decisions_b = normalize_decisions(
        [
            {"paper_key": "p1", "decision": "include"},
            {"paper_key": "p2", "decision": "exclude"},
            {"paper_key": "p3", "decision": "exclude"},
        ]
    )
    merged = merge_dual_decisions(papers, decisions_a, decisions_b)
    by_key = {item["paper_key"]: item for item in merged["items"]}
    assert by_key["p1"]["decision"] == "include"
    assert by_key["p1"]["reason"] == "in_scope"
    assert by_key["p2"]["decision"] == "unclear"
    assert by_key["p2"]["reason"] == "disagreement"
    assert by_key["p3"]["decision"] == "exclude"
    assert by_key["p4"]["decision"] == "unclear"
    assert by_key["p4"]["reason"] == "missing_screen:b"
    assert merged["flow"]["agreed_include"] == 1
    assert merged["flow"]["unclear"] == 2
    assert merged["flow"]["pending_adjudication"] == 2


def test_agreement_metrics_po_kappa_pabak():
    a = normalize_decisions(
        {"a": "include", "b": "include", "c": "exclude", "d": "exclude"}
    )
    b = normalize_decisions(
        {"a": "include", "b": "exclude", "c": "exclude", "d": "exclude"}
    )
    metrics = agreement_metrics(a, b)
    assert metrics["n"] == 4
    assert metrics["observed_agreement"] == 0.75
    assert metrics["kappa"] == 0.5
    assert metrics["pabak"] == 0.5


def test_agreement_metrics_extreme_prevalence_kappa_not_estimable():
    a = normalize_decisions({"a": "include", "b": "include", "c": "include"})
    b = normalize_decisions({"a": "include", "b": "include", "c": "include"})
    metrics = agreement_metrics(a, b)
    assert metrics["observed_agreement"] == 1.0
    assert metrics["pabak"] == 1.0
    assert metrics["kappa"] is None
    assert metrics["prevalence_extreme"] is True


def test_select_qc_sample_deterministic_and_capped():
    items = [
        {"paper_key": f"p{i}", "decision": "exclude"} for i in range(30)
    ] + [{"paper_key": "keep", "decision": "include"}]
    first = select_qc_sample(items, size=20, seed=42)
    second = select_qc_sample(items, size=20, seed=42)
    assert first == second
    assert len(first["selected"]) == 20
    assert first["excluded_total"] == 30
    assert "keep" not in first["selected"]
    capped = select_qc_sample(items, size=100, seed=42)
    assert len(capped["selected"]) == 30


def test_near_miss_items_flags_excluded_with_include_keyword():
    papers = [
        _paper("p1", "Deep graph memory for NLP"),
        _paper("p2", "Quantum optics"),
        _paper("p3", "Graph memory included paper"),
    ]
    items = [
        {"paper_key": "p1", "decision": "exclude", "reason": "excluded_keyword:survey"},
        {"paper_key": "p2", "decision": "exclude", "reason": "no_include_keyword"},
        {"paper_key": "p3", "decision": "include", "reason": "agreed"},
    ]
    criteria = ScreeningCriteria(include_keywords=("graph memory",))
    findings = near_miss_items(items, papers, criteria)
    assert findings == [
        {
            "paper_key": "p1",
            "reason": "excluded_keyword:survey",
            "matched_include_keyword": "graph memory",
        }
    ]


def test_apply_dual_overrides_keeps_pre_override():
    items = [
        {
            "paper_key": "p1",
            "decision": "unclear",
            "reason": "disagreement",
            "pre_override": None,
            "override": False,
        }
    ]
    updated = apply_dual_overrides(
        items,
        [OverrideDecision(paper_key="p1", decision="include", reason="人工裁定")],
    )
    assert updated[0]["decision"] == "include"
    assert updated[0]["reason"] == "人工裁定"
    assert updated[0]["pre_override"] == "unclear"
    assert updated[0]["override"] is True


def test_apply_dual_overrides_rejects_invalid_decision():
    items = [
        {
            "paper_key": "p1",
            "decision": "unclear",
            "reason": "disagreement",
            "pre_override": None,
            "override": False,
        }
    ]
    with pytest.raises(ValueError, match="非法人工覆盖决策"):
        apply_dual_overrides(
            items, [OverrideDecision(paper_key="p1", decision="maybe")]
        )


def test_merge_both_unclear_reason_and_agreed_uses_side_b_reason():
    papers = [_paper("p1", "A"), _paper("p2", "B")]
    decisions_a = normalize_decisions(
        {"p1": "unclear", "p2": "include"}
    )
    decisions_b = normalize_decisions(
        [{"paper_key": "p1", "decision": "unclear"}, {"paper_key": "p2", "decision": "include", "reason": "B 的理由"}]
    )
    merged = merge_dual_decisions(papers, decisions_a, decisions_b)
    by_key = {item["paper_key"]: item for item in merged["items"]}
    assert by_key["p1"]["reason"] == "both_unclear"
    assert by_key["p2"]["reason"] == "B 的理由"


def test_build_dual_report_assembles_all_sections():
    papers = [_paper("p1", "Graph memory A"), _paper("p2", "Quantum B")]
    criteria = ScreeningCriteria(include_keywords=("graph memory",))
    report = build_dual_report(
        papers,
        criteria,
        [
            {"paper_key": "p1", "decision": "exclude", "reason": "excluded_keyword:old"},
            {"paper_key": "p2", "decision": "include"},
        ],
        [
            {"paper_key": "p1", "decision": "exclude"},
            {"paper_key": "p2", "decision": "include"},
        ],
        qc_size=5,
        seed=1,
    )
    assert report["flow"]["included"] == 1
    assert report["flow"]["excluded"] == 1
    assert report["agreement"]["n"] == 2
    assert report["qc_sample"]["selected"] == ["p1"]
    assert report["near_miss"][0]["paper_key"] == "p1"
    assert report["amendments"] == []
