"""科研流水线质量门禁评测基准（P2-2）。

把 P0–P2 建立的确定性质量门禁做成**带标签样例集 + 可度量评分**：

- ``citation_grounding``  —— 引用接地（P1-1）
- ``integrity_verdict``   —— 诚信判定解析（P1-1 严格 JSON）
- ``review_binding``      —— 审稿证据绑定与决策下限（P1-2）
- ``revision_patch``      —— 修订补丁应用（P1-3）
- ``seed_verification``   —— 种子文献核验（P2-1）
- ``falsification``       —— 可证伪性结构与证伪判定（P2-3）
- ``writing_quality``     —— 写作质量纪律（P2-4，advisory 提示，不阻塞）
- ``grounding_selection`` —— 证据选片（批次 3：相关性排序 / claims 保障 / 预算）
- ``memory_governance``   —— 记忆治理（P2：预算回收 / 反馈修正 / 候选 / 批内去重）
- ``integrity_gate``      —— 完整性门控（P0-4：阻塞规则 / override / post 零容忍）
- ``revision_drift``      —— 修订防漂移（P0-3：断言强度梯子 / token 守恒 / 处置账本）
- ``claim_audit``         —— claim 级引用审计（P0-2：分级 / 未引断言 / 分层采样）
- ``novelty_check``       —— 新颖性核验（P0-1：overlap / level / 双通道时间窗）
- ``citation_verification`` —— 引用存在性门（M2：标题相似度 / DOI 门 / 三值 lookup_verified）
- ``prisma_dual``         —— PRISMA 双人盲筛（M2：合并 / 信度三报 / QC 抽样 / near-miss）
- ``ideation_contract``   —— 选题契约（M2：瓶颈陈述 / 用户方向 / 方法谱系）
- ``citation_format``     —— 引文格式（M2：GB/T 7714 + LaTeX 导出）

评分器只调用各模块既有纯函数（不复制逻辑），用例断言的是**语义期望**
（unknown_keys / verdict / decision / outcome），全部门禁期望 100% 通过。
CLI：``python -m backend.research_pipeline.benchmark [--json]``，
任何用例失败返回退出码 1，可挂 CI 或 pre-push。
"""

from __future__ import annotations

import argparse
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.chat.memory_layers import layer_token_budgets
from backend.literature.grounding import select_grounding_units
from backend.memory.admission import dedupe_facts
from backend.memory.quality_scorer import (
    MemoryQualityScorer,
    apply_candidate_budget,
    score_candidate,
)
from backend.peer_review.calibration import compute_decision_error_profile
from backend.peer_review.models import (
    Finding,
    ReviewDecision,
    ReviewerReport,
    ReviewerRole,
    Severity,
)
from backend.peer_review.reviewers import bind_findings
from backend.peer_review.synthesizer import derive_decision
from backend.research_ideation.literature_verify import verify_seeds
from backend.research_ideation.models import FalsificationPrediction, RQBrief, SeedLiterature
from backend.research_ideation.quality_gate import check_falsification
from backend.research_pipeline.benchmark_ext import (
    EXT_EXPECTED_KEYS,
    eval_citation_format,
    eval_citation_verification,
    eval_claim_audit,
    eval_ideation_contract,
    eval_integrity_gate,
    eval_novelty_check,
    eval_prisma_dual,
    eval_revision_drift,
)
from backend.research_pipeline.benchmark_ext_m3 import (
    eval_citation_metrics,
    eval_figure_trace,
    eval_literature_auto,
    eval_literature_kernel,
    eval_measurement,
    eval_perspective_queries,
    eval_presentation_qa,
    eval_source_pool,
    eval_sxs_eval,
)
from backend.research_pipeline.benchmark_ext_m4 import eval_patent_line
from backend.research_pipeline.integrity_modes import (
    check_citation_grounding,
    parse_verdict_detail,
)
from backend.research_writing.quality_check import check_writing_quality
from backend.revision_coach.coach import CoachError
from backend.revision_coach.models import RevisionRound, RevisionSession
from backend.revision_coach.patches import apply_patch, propose_patch

logger = logging.getLogger(__name__)

#: 用例数据文件（与模块同目录）
CASES_PATH = Path(__file__).with_name("benchmark_cases.json")

#: 基准覆盖的门禁类别
GATE_KINDS = (
    "citation_grounding",
    "integrity_verdict",
    "review_binding",
    "revision_patch",
    "seed_verification",
    "falsification",
    "writing_quality",
    "grounding_selection",
    "memory_governance",
    "reviewer_calibration",
    "integrity_gate",
    "revision_drift",
    "claim_audit",
    "novelty_check",
    "citation_verification",
    "prisma_dual",
    "ideation_contract",
    "citation_format",
    "literature_kernel",
    "literature_auto",
    "source_pool",
    "measurement",
    "citation_metrics",
    "sxs_eval",
    "perspective_queries",
    "figure_trace",
    "presentation_qa",
    "patent_line",
)


@dataclass
class CaseResult:
    kind: str
    name: str
    passed: bool
    expected: Dict[str, Any]
    actual: Dict[str, Any]
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "passed": self.passed,
            "expected": self.expected,
            "actual": self.actual,
            "error": self.error,
        }


@dataclass
class BenchmarkReport:
    results: List[CaseResult] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def passed(self) -> int:
        return sum(1 for r in self.results if r.passed)

    @property
    def failed(self) -> int:
        return self.total - self.passed

    def gates(self) -> Dict[str, Dict[str, Any]]:
        gates: Dict[str, Dict[str, Any]] = {}
        for result in self.results:
            gate = gates.setdefault(result.kind, {"total": 0, "passed": 0})
            gate["total"] += 1
            if result.passed:
                gate["passed"] += 1
        for gate in gates.values():
            gate["accuracy"] = gate["passed"] / gate["total"] if gate["total"] else 0.0
        return gates

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total": self.total,
            "passed": self.passed,
            "failed": self.failed,
            "gates": self.gates(),
            "cases": [r.to_dict() for r in self.results],
        }


def load_cases(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """读取用例 JSON（缺文件/非法 schema 抛 ValueError）。"""
    case_path = path or CASES_PATH
    if not case_path.is_file():
        raise ValueError(f"评测用例文件不存在: {case_path}")
    data = json.loads(case_path.read_text(encoding="utf-8"))
    cases = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"评测用例 schema 非法（缺少非空 cases 列表）: {case_path}")
    return cases


# ── 门禁评估器 ────────────────────────────────────────────────────────────


def _eval_citation(case: Dict[str, Any]) -> Dict[str, Any]:
    result = check_citation_grounding(case["draft"], case.get("paper_keys") or [])
    unknown = list(result.get("unknown_keys") or [])
    return {"unknown_keys": unknown, "passed": not unknown}


def _eval_verdict(case: Dict[str, Any]) -> Dict[str, Any]:
    verdict, _reasoning = parse_verdict_detail(case["judge_output"])
    return {"verdict": verdict.value}


def _eval_review(case: Dict[str, Any]) -> Dict[str, Any]:
    findings = tuple(
        Finding(
            role=ReviewerRole.METHODOLOGY,
            severity=Severity(item["severity"]),
            title=item.get("title", "t"),
            detail=item.get("detail", ""),
            evidence=item.get("evidence", ""),
        )
        for item in case.get("findings") or ()
    )
    bound = bind_findings(
        findings,
        case.get("paper_content", ""),
        case.get("paper_keys"),
    )
    report = ReviewerReport(role=ReviewerRole.METHODOLOGY, findings=bound)
    return {
        "bound": [finding.evidence_ok for finding in bound],
        "decision": derive_decision([report]).value,
    }


def _eval_patch(case: Dict[str, Any]) -> Dict[str, Any]:
    session = RevisionSession(
        id="benchmark",
        project_id="benchmark",
        roadmap=tuple(case.get("roadmap") or ()),
        rounds=(
            RevisionRound(
                round_number=1,
                started_at=datetime.now(timezone.utc),  # noqa: UP017 — py38 兼容
            ),
        ),
    )
    session = propose_patch(
        session,
        case["old_text"],
        case["new_text"],
        case.get("roadmap_item", ""),
    )
    try:
        _updated, new_draft = apply_patch(session, session.patches[0].id, case["draft"])
    except CoachError as exc:
        return {"outcome": "rejected", "error": str(exc)}
    return {"outcome": "applied", "draft": new_draft}


def _eval_seed(case: Dict[str, Any]) -> Dict[str, Any]:
    seeds = tuple(
        SeedLiterature(
            title=item["title"],
            authors=tuple(item.get("authors") or ()),
            year=item.get("year"),
            url=item.get("url"),
            relevance_note=item.get("relevance_note", ""),
        )
        for item in case.get("seeds") or ()
    )
    verified = verify_seeds(seeds, case.get("workspace_papers") or [])
    return {
        "verified": [seed.is_verified for seed in verified],
        "titles": [seed.title for seed in verified],
    }


def _eval_falsification(case: Dict[str, Any]) -> Dict[str, Any]:
    predictions = tuple(
        FalsificationPrediction(
            minimal_experiment=item.get("minimal_experiment", ""),
            metric=item.get("metric", ""),
            expected_direction=item.get("expected_direction", ""),
            load_bearing_variable=item.get("load_bearing_variable", ""),
            negative_control=item.get("negative_control", ""),
            executed=bool(item.get("executed", False)),
            observed_direction=item.get("observed_direction", ""),
            observed_note=item.get("observed_note", ""),
        )
        for item in case.get("predictions") or ()
    )
    brief = RQBrief(
        research_question=case.get("research_question", ""),
        hypotheses=(),
        key_concepts=(),
        method_hints=(),
        seed_literature=(),
        user_intent=case.get("user_intent", "exploratory"),
        falsification_predictions=predictions,
    )
    result = check_falsification(brief)
    return {
        "codes": [issue.code for issue in result.issues],
        "blocking": result.blocking,
    }


def _eval_writing_quality(case: Dict[str, Any]) -> Dict[str, Any]:
    report = check_writing_quality(
        case.get("text", ""),
        requires_citations=bool(case.get("requires_citations", False)),
    )
    return {
        "kinds": sorted({issue.kind for issue in report.issues}),
        "clean": report.clean,
    }


def _eval_grounding(case: Dict[str, Any]) -> Dict[str, Any]:
    units = select_grounding_units(
        case.get("query", ""),
        case.get("papers") or (),
        case.get("claims") or (),
        max_units=int(case.get("max_units", 8)),
        max_chars=int(case.get("max_chars", 1200)),
        snippet_chars=int(case.get("snippet_chars", 200)),
        max_claim_units=int(case.get("max_claim_units", 3)),
    )
    return {
        "paper_keys": [u.paper_key for u in units if u.kind == "abstract"],
        "claim_texts": [u.text for u in units if u.kind == "claim"],
        "claim_verdicts": [u.verdict for u in units if u.kind == "claim"],
        "unit_count": len(units),
        "chars": sum(len(u.text) for u in units),
    }


def _eval_memory_governance(case: Dict[str, Any]) -> Dict[str, Any]:
    """记忆治理评测：budget / feedback / candidates / dedupe 四种 op。"""
    op = str(case.get("op") or "")
    if op == "budget":
        return {
            "budgets": layer_token_budgets(
                int(case["total"]), case.get("active_layers")
            )
        }
    if op == "feedback":
        scorer = MemoryQualityScorer(now_ms=float(case["now_ms"]))
        base = case["base"]
        up = dict(base, user_feedback="up")
        down = dict(base, user_feedback="down")
        return {
            "up_gt_base": scorer.calculate_quality_score(up)
            > scorer.calculate_quality_score(base),
            "down_lt_base": scorer.calculate_quality_score(down)
            < scorer.calculate_quality_score(base),
            "up_protected": scorer.should_delete(
                dict(case["up_old"], user_feedback="up")
            )
            is False,
        }
    if op == "candidates":
        scorer = MemoryQualityScorer(now_ms=float(case["now_ms"]))
        threshold = float(case.get("threshold", 0.55))
        ids = [
            record["id"]
            for record in case.get("records") or ()
            if score_candidate(record, scorer, threshold) is not None
        ]
        if "max_ratio" in case:
            # P4: 分位预算 —— 按库内最差比例截断（与路由同口径）。
            library_size = int(case.get("library_size", len(ids)))
            cands = [{"id": cid} for cid in ids]
            kept = apply_candidate_budget(cands, library_size, float(case["max_ratio"]))
            ids = [c["id"] for c in kept]
        return {"candidate_ids": ids}
    if op == "dedupe":
        return {
            "kept": [f["content"] for f in dedupe_facts(case.get("facts") or ())]
        }
    if op == "observation":
        # M3 观察层纯函数回归：stale 判定 / proof 强度信号 / triage 分流
        from backend.memory.observation import is_stale
        from backend.memory.observation_consolidation import triage_fact
        from backend.memory.scoring import proof_factor

        result: Dict[str, Any] = {}
        if "stale_pairs" in case:
            result["stale_flags"] = [
                is_stale(pair) for pair in case.get("stale_pairs") or ()
            ]
        if "proof_counts" in case:
            # 只比较是否越过中性 0.5（避免浮点字面量进 JSON 期望）
            result["proof_gt_half"] = [
                proof_factor({"proof_count": n}) > 0.5
                for n in case.get("proof_counts") or ()
            ]
        if "triage" in case:
            triage = case["triage"]
            decision = triage_fact(
                triage["content"], triage.get("candidates") or ()
            )
            result["triage_kind"] = decision.kind
            result["triage_target"] = decision.observation_id
        return result
    return {"error": f"unknown op: {op}"}


def _eval_reviewer_calibration(case: Dict[str, Any]) -> Dict[str, Any]:
    """审稿面板校准（第 10 类）：合成 (gold, predicted) 决策对 → 误差画像。"""
    pairs = [
        (
            ReviewDecision(str(item["expected"]).strip().lower()),
            ReviewDecision(str(item["predicted"]).strip().lower()),
        )
        for item in case.get("pairs") or ()
    ]
    profile = compute_decision_error_profile(pairs).to_dict()
    return {
        "n": profile["n"],
        "exact_agreement": profile["exact_agreement"],
        "acceptable_gold_n": profile["acceptable_gold_n"],
        "reject_gold_n": profile["reject_gold_n"],
        "fnr": profile["fnr"],
        "fpr": profile["fpr"],
        "balanced_accuracy": profile["balanced_accuracy"],
        "passed": profile["passed"],
        "missing_sides": profile["missing_sides"],
        "minor_major_boundary": profile["minor_major_boundary"],
    }


_EVALUATORS = {
    "citation_grounding": _eval_citation,
    "integrity_verdict": _eval_verdict,
    "review_binding": _eval_review,
    "revision_patch": _eval_patch,
    "seed_verification": _eval_seed,
    "falsification": _eval_falsification,
    "writing_quality": _eval_writing_quality,
    "grounding_selection": _eval_grounding,
    "memory_governance": _eval_memory_governance,
    "reviewer_calibration": _eval_reviewer_calibration,
    "integrity_gate": eval_integrity_gate,
    "revision_drift": eval_revision_drift,
    "claim_audit": eval_claim_audit,
    "novelty_check": eval_novelty_check,
    "citation_verification": eval_citation_verification,
    "prisma_dual": eval_prisma_dual,
    "ideation_contract": eval_ideation_contract,
    "citation_format": eval_citation_format,
    "literature_kernel": eval_literature_kernel,
    "literature_auto": eval_literature_auto,
    "source_pool": eval_source_pool,
    "measurement": eval_measurement,
    "citation_metrics": eval_citation_metrics,
    "sxs_eval": eval_sxs_eval,
    "perspective_queries": eval_perspective_queries,
    "figure_trace": eval_figure_trace,
    "presentation_qa": eval_presentation_qa,
    "patent_line": eval_patent_line,
}


def _check_expected(  # noqa: PLR0911 — 按门禁类别早退，语义清晰
    kind: str, expected: Dict[str, Any], actual: Dict[str, Any]
) -> bool:
    if kind == "citation_grounding":
        guess_pass = not expected["unknown_keys"]
        return (
            actual["unknown_keys"] == expected["unknown_keys"]
            and actual["passed"] == expected.get("passed", guess_pass)
        )
    if kind == "integrity_verdict":
        return actual["verdict"] == expected["verdict"]
    if kind == "review_binding":
        return (
            actual["bound"] == expected["bound"]
            and actual["decision"] == expected["decision"]
        )
    if kind == "revision_patch":
        if actual["outcome"] != expected["outcome"]:
            return False
        if expected["outcome"] == "applied":
            needle = expected.get("draft_contains", "")
            return needle in actual.get("draft", "")
        return True
    if kind == "seed_verification":
        return actual["verified"] == expected["verified"]
    if kind == "falsification":
        if "codes" in expected and actual["codes"] != expected["codes"]:
            return False
        if "blocking" in expected and actual["blocking"] != expected["blocking"]:
            return False
        return True
    if kind == "writing_quality":
        if "kinds" in expected and actual["kinds"] != sorted(expected["kinds"]):
            return False
        if "clean" in expected and actual["clean"] != expected["clean"]:
            return False
        return True
    if kind == "grounding_selection":
        known = {
            "paper_keys",
            "claim_texts",
            "claim_verdicts",
            "unit_count",
            "chars_lte",
        }
        if set(expected) - known:
            return False  # 拼错的期望键不得静默通过
        if "paper_keys" in expected and actual["paper_keys"] != expected["paper_keys"]:
            return False
        if "claim_texts" in expected and actual["claim_texts"] != expected["claim_texts"]:
            return False
        if (
            "claim_verdicts" in expected
            and actual["claim_verdicts"] != expected["claim_verdicts"]
        ):
            return False
        if "unit_count" in expected and actual["unit_count"] != expected["unit_count"]:
            return False
        if "chars_lte" in expected and actual["chars"] > expected["chars_lte"]:
            return False
        return True
    if kind == "memory_governance":
        if not expected:
            return False  # 空期望是恒真断言，不允许静默通过
        known = {
            "budgets",
            "up_gt_base",
            "down_lt_base",
            "up_protected",
            "candidate_ids",
            "kept",
            "stale_flags",
            "proof_gt_half",
            "triage_kind",
            "triage_target",
        }
        if set(expected) - known:
            return False  # 拼错的期望键不得静默通过
        if "error" in actual:
            return False
        if "budgets" in expected and actual.get("budgets") != expected["budgets"]:
            return False
        for key in (
            "up_gt_base",
            "down_lt_base",
            "up_protected",
            "candidate_ids",
            "kept",
            "stale_flags",
            "proof_gt_half",
            "triage_kind",
            "triage_target",
        ):
            if key in expected and actual.get(key) != expected[key]:
                return False
        return True
    if kind == "reviewer_calibration":
        if not expected:
            return False  # 空期望是恒真断言，不允许静默通过
        known = {
            "n",
            "exact_agreement",
            "acceptable_gold_n",
            "reject_gold_n",
            "fnr",
            "fpr",
            "balanced_accuracy",
            "passed",
            "missing_sides",
            "minor_major_boundary",
        }
        if set(expected) - known:
            return False  # 拼错的期望键不得静默通过
        return all(actual.get(key) == value for key, value in expected.items())
    if kind == "integrity_gate":
        if not expected:
            return False
        known = {
            "passed",
            "pending_modes",
            "failure_modes",
            "override_rejected",
        }
        if set(expected) - known:
            return False
        return all(actual.get(key) == value for key, value in expected.items())
    if kind == "revision_drift":
        if not expected:
            return False
        known = {
            "status",
            "kinds",
            "pending_count",
            "token_ok",
            "token_pending",
            "ok",
            "numbers_added",
            "numbers_removed",
            "citations_added",
            "citations_removed",
            "tier",
            "hits",
        }
        if set(expected) - known or "error" in actual:
            return False
        return all(actual.get(key) == value for key, value in expected.items())
    if kind == "claim_audit":
        if not expected:
            return False
        known = {
            "severity",
            "warn_kind",
            "blocks_export",
            "count",
            "claims",
            "triggers",
            "selected",
        }
        if set(expected) - known or "error" in actual:
            return False
        return all(actual.get(key) == value for key, value in expected.items())
    if kind == "novelty_check":
        if not expected:
            return False
        known = {
            "overlap",
            "level",
            "level_label",
            "parsed",
            "signature_terms",
            "alias_terms",
            "kept",
        }
        if set(expected) - known or "error" in actual:
            return False
        return all(actual.get(key) == value for key, value in expected.items())
    if kind in EXT_EXPECTED_KEYS:
        if not expected:
            return False
        if set(expected) - EXT_EXPECTED_KEYS[kind] or "error" in actual:
            return False
        return all(actual.get(key) == value for key, value in expected.items())
    return False


def _eval_case(case: Dict[str, Any]) -> CaseResult:
    kind = str(case.get("kind") or "")
    name = str(case.get("name") or "")
    evaluator = _EVALUATORS.get(kind)
    if evaluator is None:
        return CaseResult(
            kind=kind,
            name=name,
            passed=False,
            expected=case.get("expected") or {},
            actual={},
            error=f"未知用例类别: {kind}",
        )
    expected = case.get("expected") or {}
    try:
        actual = evaluator(case)
    except Exception as exc:  # noqa: BLE001 — 单例异常不中断整个基准
        logger.warning("评测用例执行失败: %s (%s)", name, exc)
        return CaseResult(
            kind=kind,
            name=name,
            passed=False,
            expected=expected,
            actual={},
            error=f"{type(exc).__name__}: {exc}",
        )
    passed = _check_expected(kind, expected, actual)
    return CaseResult(
        kind=kind,
        name=name,
        passed=passed,
        expected=expected,
        actual=actual,
    )


def run_benchmark(cases: Optional[List[Dict[str, Any]]] = None) -> BenchmarkReport:
    """运行评测基准（缺省加载 ``benchmark_cases.json``）。"""
    case_list = cases if cases is not None else load_cases()
    return BenchmarkReport(results=[_eval_case(case) for case in case_list])


# ── 报告与 CLI ────────────────────────────────────────────────────────────


def format_report(report: BenchmarkReport) -> str:
    """把报告渲染为终端文本（门禁汇总 + 失败明细）。"""
    lines = ["科研流水线质量门禁评测基准", "=" * 40]
    for kind, gate in report.gates().items():
        lines.append(
            f"  {kind:<20} {gate['passed']}/{gate['total']}"
            f"  accuracy={gate['accuracy']:.2f}"
        )
    lines.append(f"总计: {report.passed}/{report.total} passed, {report.failed} failed")
    failed = results_failed(report)
    if failed:
        lines.append("-" * 40)
        for result in failed:
            lines.append(f"[FAIL] {result.kind}/{result.name}")
            if result.error:
                lines.append(f"  error: {result.error}")
            lines.append(f"  expected: {json.dumps(result.expected, ensure_ascii=False)}")
            lines.append(f"  actual:   {json.dumps(result.actual, ensure_ascii=False)}")
    return "\n".join(lines)


def results_failed(report: BenchmarkReport) -> List[CaseResult]:
    return [r for r in report.results if not r.passed]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="科研流水线质量门禁评测基准")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON 报告")
    args = parser.parse_args(argv)

    report = run_benchmark()
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))  # noqa: T201 — CLI 输出
    else:
        print(format_report(report))  # noqa: T201 — CLI 输出
    return 0 if report.failed == 0 else 1


__all__ = [
    "CASES_PATH",
    "GATE_KINDS",
    "BenchmarkReport",
    "CaseResult",
    "format_report",
    "load_cases",
    "main",
    "run_benchmark",
]


if __name__ == "__main__":
    raise SystemExit(main())
