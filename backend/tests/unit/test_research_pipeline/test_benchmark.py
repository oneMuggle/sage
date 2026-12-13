"""科研流水线评测基准（P2-2）测试：全过断言 + 探针 + 失败路径 + CLI。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from backend.peer_review.models import Finding, ReviewerReport, ReviewerRole, Severity
from backend.peer_review.reviewers import bind_findings
from backend.peer_review.synthesizer import derive_decision
from backend.research_ideation.literature_verify import verify_seeds
from backend.research_ideation.models import (
    FalsificationPrediction,
    RQBrief,
    SeedLiterature,
)
from backend.research_ideation.quality_gate import check_falsification
from backend.research_pipeline import benchmark
from backend.research_pipeline.benchmark import (
    GATE_KINDS,
    format_report,
    load_cases,
    main,
    run_benchmark,
)
from backend.research_pipeline.integrity_modes import (
    check_citation_grounding,
    parse_verdict_detail,
)
from backend.research_writing.quality_check import check_writing_quality
from backend.revision_coach.coach import CoachError
from backend.revision_coach.models import RevisionRound, RevisionSession
from backend.revision_coach.patches import apply_patch, propose_patch


def test_benchmark_all_cases_pass():
    report = run_benchmark()
    assert report.total >= 36
    assert report.failed == 0, format_report(report)
    gates = report.gates()
    assert set(gates.keys()) == set(GATE_KINDS)
    for gate in gates.values():
        assert gate["accuracy"] == 1.0


def test_load_cases_schema():
    cases = load_cases()
    assert len(cases) >= 36
    for case in cases:
        assert case["kind"] in GATE_KINDS
        assert case["name"]
        assert isinstance(case["expected"], dict)


# ── 探针：直测底层函数，防止 fixture 与实现脱节 ────────────────────────────


def test_probe_citation_grounding():
    result = check_citation_grounding("见 [cite:missing]", ["p1"])
    assert result["unknown_keys"] == ["missing"]


def test_probe_verdict_parsing():
    verdict, _ = parse_verdict_detail('{"verdict": "fail", "reasoning": "x"}')
    assert verdict.value == "fail"


def test_probe_review_binding_decision():
    paper = "我们在三个数据集上对比了基线方法。"
    finding = Finding(
        role=ReviewerRole.METHODOLOGY,
        severity=Severity.CRITICAL,
        title="t",
        detail="d",
        evidence="三个数据集上对比了基线方法",
    )
    bound = bind_findings([finding], paper)
    report = ReviewerReport(role=ReviewerRole.METHODOLOGY, findings=bound)
    assert bound[0].evidence_ok is True
    assert derive_decision([report]).value == "reject"


def test_probe_revision_patch_apply():
    session = RevisionSession(
        id="probe",
        project_id="probe",
        roadmap=(),
        rounds=(
            RevisionRound(
                round_number=1,
                started_at=datetime.now(timezone.utc),  # noqa: UP017 — py38 兼容
            ),
        ),
    )
    session = propose_patch(session, "实验只覆盖了单一模型", "实验覆盖三个模型")
    _updated, draft = apply_patch(session, session.patches[0].id, "实验只覆盖了单一模型。")
    assert "实验覆盖三个模型" in draft
    with pytest.raises(CoachError):
        apply_patch(session, "ghost", "x")


def test_probe_seed_verification():
    seeds = (
        SeedLiterature(
            title="检索增强生成",
            authors=(),
            year=None,
            url=None,
            relevance_note="",
        ),
    )
    verified = verify_seeds(seeds, [{"paper_key": "p2", "title": "检索增强生成综述"}])
    assert verified[0].is_verified is True


def _falsification_brief(**prediction_overrides) -> RQBrief:
    payload = {
        "minimal_experiment": "在 200 条标注样本上对比有无检索增强",
        "metric": "幻觉率",
        "expected_direction": "decrease",
        "load_bearing_variable": "检索增强上下文",
        "negative_control": "改用 BM25 召回替代",
        "executed": False,
        "observed_direction": "",
    }
    payload.update(prediction_overrides)
    prediction = FalsificationPrediction(**payload)
    return RQBrief(
        research_question="检索增强能否降低长文本问答的幻觉率？",
        hypotheses=(),
        key_concepts=(),
        method_hints=(),
        seed_literature=(),
        user_intent="exploratory",
        falsification_predictions=(prediction,),
    )


def test_probe_falsification_structure():
    """直测第 6 类门禁的底层判定，防止 benchmark fixture 与实现脱节。"""
    ok = check_falsification(_falsification_brief())
    assert ok.issues == ()
    assert ok.blocking is False
    assert ok.prediction_count == 1

    falsified = check_falsification(
        _falsification_brief(executed=True, observed_direction="increase")
    )
    assert [issue.code for issue in falsified.issues] == ["falsified"]
    assert falsified.blocking is True


def test_probe_writing_quality():
    """直测第 7 类门禁的底层判定。"""
    assert "writing_quality" in GATE_KINDS
    clean = check_writing_quality(
        "检索增强显著降低幻觉率 [cite:p1]。", requires_citations=True
    )
    assert clean.clean is True
    flagged = check_writing_quality(
        "值得注意的是，所有模型都会产生幻觉。", requires_citations=True
    )
    assert sorted({issue.kind for issue in flagged.issues}) == [
        "throat_clearing",
        "uncited_strong_claim",
    ]


def test_probe_grounding_selection():
    """直测第 8 类门禁的底层判定。"""
    from backend.literature.grounding import select_grounding_units

    assert "grounding_selection" in GATE_KINDS
    units = select_grounding_units(
        "检索增强",
        [
            {"paper_key": "pa", "abstract": "蛋白质折叠。"},
            {"paper_key": "pb", "abstract": "检索增强生成。"},
        ],
        (),
    )
    assert units[0].paper_key == "pb"


def test_grounding_case_with_unknown_expected_key_fails():
    """拼错的期望键不得静默通过。"""
    report = run_benchmark(
        [
            {
                "kind": "grounding_selection",
                "name": "typo_key",
                "query": "检索增强",
                "papers": [{"paper_key": "p1", "abstract": "检索增强生成。"}],
                "expected": {"chars_max": 25},  # 正确键是 chars_lte
            }
        ]
    )
    assert report.failed == 1


# ── 失败路径与 CLI ─────────────────────────────────────────────────────────


def test_benchmark_reports_failure_and_report_text():
    bad_case = {
        "kind": "citation_grounding",
        "name": "deliberately_wrong",
        "draft": "无引用。",
        "paper_keys": [],
        "expected": {"unknown_keys": ["ghost"], "passed": False},
    }
    report = run_benchmark([bad_case])
    assert report.failed == 1
    text = format_report(report)
    assert "[FAIL] citation_grounding/deliberately_wrong" in text
    assert "expected:" in text
    assert "actual:" in text


def test_benchmark_unknown_kind_is_failure():
    report = run_benchmark([{"kind": "nope", "name": "x", "expected": {}}])
    assert report.failed == 1
    assert "未知用例类别" in report.results[0].error


def test_cli_json_success(capsys):
    code = main(["--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["failed"] == 0
    assert payload["total"] >= 15


def test_cli_exit_code_on_failure(tmp_path, monkeypatch, capsys):
    bad_path = tmp_path / "bad_cases.json"
    bad_path.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "kind": "integrity_verdict",
                        "name": "wrong",
                        "judge_output": '{"verdict": "pass"}',
                        "expected": {"verdict": "fail"},
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(benchmark, "CASES_PATH", bad_path)
    code = main([])
    assert code == 1
    assert "[FAIL]" in capsys.readouterr().out


def test_probe_memory_governance():
    """P2: 第 9 类 memory_governance 可经同一评测框架执行。"""
    assert "memory_governance" in GATE_KINDS
    report = run_benchmark(
        [
            {
                "kind": "memory_governance",
                "name": "budget_single_layer",
                "op": "budget",
                "total": 100,
                "active_layers": ["episodic"],
                "expected": {
                    "budgets": {
                        "profile": 0,
                        "working": 0,
                        "summary": 0,
                        "episodic": 100,
                        "semantic": 0,
                    }
                },
            }
        ]
    )
    assert report.failed == 0


def test_memory_governance_unknown_expected_key_fails():
    """P2: 拼错的期望键不得在 memory_governance 类别静默通过。"""
    report = run_benchmark(
        [
            {
                "kind": "memory_governance",
                "name": "typo_key",
                "op": "budget",
                "total": 100,
                "active_layers": ["episodic"],
                "expected": {"bugets": {"episodic": 100}},  # 正确键是 budgets
            }
        ]
    )
    assert report.failed == 1


def test_probe_memory_governance_candidates_budget():
    """P4: candidates op 支持 max_ratio 分位预算截断（与路由同口径）。"""
    report = run_benchmark(
        [
            {
                "kind": "memory_governance",
                "name": "budget_trim",
                "op": "candidates",
                "now_ms": 1800000000000,
                "threshold": 0.55,
                "max_ratio": 0.1,
                "library_size": 20,
                "records": [
                    {
                        "id": "c1",
                        "content": "旧的低价值记忆一",
                        "importance": 1,
                        "created_at": 1400000000000,
                        "access_count": 0,
                    },
                    {
                        "id": "c2",
                        "content": "旧的低价值记忆二",
                        "importance": 1,
                        "created_at": 1400000000000,
                        "access_count": 0,
                    },
                    {
                        "id": "c3",
                        "content": "旧的低价值记忆三",
                        "importance": 1,
                        "created_at": 1400000000000,
                        "access_count": 0,
                    },
                ],
                "expected": {"candidate_ids": ["c1", "c2"]},
            }
        ]
    )
    assert report.failed == 0

