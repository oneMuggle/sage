from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from backend.literature.dual_screen import (
    agreement_metrics,
    build_dual_report,
    near_miss_items,
    normalize_decisions,
    select_qc_sample,
)
from backend.literature.models import PaperRecord
from backend.literature.screening import ScreeningCriteria
from backend.literature.verify import (
    compare_metadata,
    title_similarity,
    verify_paper_metadata,
)
from backend.research_ideation.models import (
    MethodLineageNode,
    RQBrief,
    UserDirectionDisposition,
)
from backend.research_ideation.novelty_check import (
    CollisionCandidate,
    NoveltyQueryTerms,
    compute_level,
    filter_and_score,
    level_label,
    parse_query_terms,
    score_overlap,
)
from backend.research_ideation.quality_gate import evaluate_brief_quality
from backend.research_pipeline.fact_check import (
    classify_claim_audit,
    scan_uncited_assertions,
    select_claims_for_audit,
)
from backend.research_pipeline.integrity_modes import (
    FailureMode,
    IntegrityModesReport,
    ModeCheckResult,
    ModeVerdict,
    apply_override,
)
from backend.research_writing.latex_export import render_latex_bundle
from backend.research_writing.references import format_draft_with_references
from backend.revision_coach.drift import (
    DriftDisposition,
    assess_revision_drift,
    check_token_conservation,
    sentence_strength,
)


def eval_integrity_gate(case: Dict[str, Any]) -> Dict[str, Any]:
    """完整性门控：合成 7 模式判定 → 阻塞/待裁定/passed 与 override 效果。"""
    raw_verdicts = case.get("verdicts") or {}
    results = []
    for mode in FailureMode:
        raw = str(raw_verdicts.get(mode.value, "pass")).strip().lower()
        results.append(
            ModeCheckResult(
                mode=mode, verdict=ModeVerdict(raw), reasoning="benchmark"
            )
        )
    grounding = None
    if "grounding_unknown" in case:
        grounding = {
            "checked": True,
            "paper_count": int(case.get("paper_count", 3)),
            "unknown_keys": list(case.get("grounding_unknown") or ()),
        }
    strict = case.get("strict")
    if strict is None:
        strict = str(case.get("stage") or "") == "post_integrity"
    report = IntegrityModesReport(
        results=results,
        stage=str(case.get("stage") or ""),
        grounding=grounding,
        strict=bool(strict),
        report_id="benchmark",
    )
    override_rejected = False
    for item in case.get("overrides") or ():
        try:
            report = apply_override(
                report, item["mode"], item["action"], item.get("reason", "")
            )
        except ValueError:
            override_rejected = True
    return {
        "passed": report.passed,
        "pending_modes": [r.mode.value for r in report.pending_items],
        "failure_modes": [r.mode.value for r in report.failures],
        "override_rejected": override_rejected,
    }


def eval_revision_drift(case: Dict[str, Any]) -> Dict[str, Any]:
    """修订防漂移：assess（findings+token+处置）/ tokens / strength。"""
    op = str(case.get("op") or "assess")
    if op == "tokens":
        result = check_token_conservation(case.get("old", ""), case.get("new", ""))
        return {
            "ok": result["ok"],
            "numbers_added": result["numbers"]["added"],
            "numbers_removed": result["numbers"]["removed"],
            "citations_added": result["citations"]["added"],
            "citations_removed": result["citations"]["removed"],
        }
    if op == "strength":
        tier, hits = sentence_strength(case.get("sentence", ""))
        return {"tier": tier, "hits": list(hits)}
    dispositions = [
        DriftDisposition(
            kind=str(item["kind"]),
            old_text=str(item["old_text"]),
            action=str(item["action"]),
            reason=str(item.get("reason", "")),
        )
        for item in case.get("dispositions") or ()
    ]
    report = assess_revision_drift(
        case.get("old", ""), case.get("new", ""), dispositions
    )
    return {
        "status": report["status"],
        "kinds": [finding["kind"] for finding in report["findings"]],
        "pending_count": report["pending_count"],
        "token_ok": report["token_conservation"]["ok"],
        "token_pending": report.get("token_pending", False),
    }


def eval_claim_audit(case: Dict[str, Any]) -> Dict[str, Any]:
    """claim 级引用审计：classify（分级）/ uncited（未引断言）/ select（分层采样）。"""
    op = str(case.get("op") or "classify")
    if op == "uncited":
        findings = scan_uncited_assertions(case.get("draft", ""))
        return {
            "count": len(findings),
            "claims": [item["claim"] for item in findings],
            "triggers": [item["trigger"] for item in findings],
        }
    if op == "select":
        selected = select_claims_for_audit(
            case.get("draft", ""), max_claims=int(case.get("max_claims", 20))
        )
        return {"selected": selected, "count": len(selected)}
    classified = classify_claim_audit(case.get("item") or {})
    return {
        "severity": classified["severity"],
        "warn_kind": classified["warn_kind"],
        "blocks_export": classified["blocks_export"],
    }


def eval_novelty_check(case: Dict[str, Any]) -> Dict[str, Any]:
    """新颖性核验：overlap / level / terms / filter（双通道窗）。"""
    op = str(case.get("op") or "")
    raw_terms = case.get("terms") or {}
    terms = NoveltyQueryTerms(
        signature_terms=tuple(raw_terms.get("signature_terms") or ()),
        alias_terms=tuple(raw_terms.get("alias_terms") or ()),
    )
    if op == "overlap":
        candidate = CollisionCandidate(
            title=str(case.get("title") or ""),
            year=case.get("year"),
            abstract=str(case.get("abstract") or ""),
        )
        return {"overlap": score_overlap(terms, candidate, case.get("channel"))}
    if op == "level":
        overlaps = [int(value) for value in case.get("overlaps") or ()]
        level = compute_level(overlaps)
        return {"level": level, "level_label": level_label(level)}
    if op == "terms":
        parsed = parse_query_terms(str(case.get("raw") or ""))
        if parsed is None:
            return {"parsed": False}
        return {
            "parsed": True,
            "signature_terms": list(parsed.signature_terms),
            "alias_terms": list(parsed.alias_terms),
        }
    if op == "filter":
        candidates = [
            CollisionCandidate(
                title=str(item.get("title") or ""),
                year=item.get("year"),
                month=item.get("month"),
            )
            for item in case.get("candidates") or ()
        ]
        now = datetime.strptime(
            str(case.get("now") or "2026-12-01"), "%Y-%m-%d"
        ).replace(tzinfo=timezone.utc)  # noqa: UP017 — py38 兼容
        scored = filter_and_score(candidates, terms, now)
        return {
            "kept": [
                {"title": c.title, "channel": c.channel, "overlap": c.overlap}
                for c in scored
            ]
        }
    return {"error": f"unknown op: {op}"}


def _paper_from_case(item: Dict[str, Any]) -> PaperRecord:
    return PaperRecord(
        paper_key=str(item.get("paper_key") or ""),
        title=str(item.get("title") or ""),
        authors=tuple(str(author) for author in (item.get("authors") or ())),
        year=(str(item["year"]) if item.get("year") is not None else None),
        venue=item.get("venue"),
        doi=item.get("doi"),
        url=item.get("url"),
        abstract=item.get("abstract"),
    )


class _StaticLookup:
    """benchmark 用固定返回值的 MetadataLookup（不发网络请求）。"""

    def __init__(self, name: str, candidate: Optional[Dict[str, Any]]) -> None:
        self.name = name
        self._candidate = candidate

    def lookup(self, paper: PaperRecord) -> Optional[Dict[str, Any]]:
        return self._candidate


def eval_citation_verification(case: Dict[str, Any]) -> Dict[str, Any]:
    op = str(case.get("op") or "")
    if op == "similarity":
        return {
            "similarity": title_similarity(
                str(case.get("left") or ""), str(case.get("right") or "")
            )
        }
    paper = _paper_from_case(case.get("paper") or {})
    if op == "compare":
        match = compare_metadata(paper, case.get("candidate") or {})
        return {
            "matched": match.matched,
            "title_exact": match.title_exact,
            "first_author_match": match.first_author_match,
            "year_match": match.year_match,
        }
    lookups = [
        _StaticLookup(str(item.get("name") or f"lookup{i}"), item.get("candidate"))
        for i, item in enumerate(case.get("lookups") or ())
    ]
    verdict = verify_paper_metadata(
        paper, lookups, min_consensus=int(case.get("min_consensus", 2))
    )
    return {
        "status": verdict.status,
        "lookup_verified": verdict.lookup_verified,
        "reasons": [
            str(check.get("reason") or ("ok" if check.get("ok") else ""))
            for check in verdict.checks
        ],
    }


def eval_prisma_dual(case: Dict[str, Any]) -> Dict[str, Any]:
    op = str(case.get("op") or "merge")
    papers = [_paper_from_case(item) for item in case.get("papers") or ()]
    if op == "agreement":
        metrics = agreement_metrics(
            normalize_decisions(case.get("decisions_a") or {}),
            normalize_decisions(case.get("decisions_b") or {}),
        )
        return {
            "n": metrics["n"],
            "observed_agreement": metrics["observed_agreement"],
            "kappa": metrics["kappa"],
            "pabak": metrics["pabak"],
        }
    if op == "qc":
        return select_qc_sample(
            case.get("items") or (),
            size=int(case.get("size", 20)),
            seed=int(case.get("seed", 42)),
        )
    if op == "near_miss":
        criteria = ScreeningCriteria.from_dict(case.get("criteria") or {})
        return {
            "pairs": [
                f"{finding['paper_key']}:{finding['matched_include_keyword']}"
                for finding in near_miss_items(
                    case.get("items") or (), papers, criteria
                )
            ]
        }
    criteria = ScreeningCriteria.from_dict(case.get("criteria") or {})
    report = build_dual_report(
        papers,
        criteria,
        case.get("decisions_a") or [],
        case.get("decisions_b") or [],
        qc_size=int(case.get("qc_size", 20)),
        seed=int(case.get("seed", 42)),
    )
    return {
        "decisions": {i["paper_key"]: i["decision"] for i in report["items"]},
        "reasons": {i["paper_key"]: i["reason"] for i in report["items"]},
        "flow": report["flow"],
    }


_CONTRACT_CODES = frozenset(
    {
        "missing_bottleneck",
        "bottleneck_needs_citations",
        "bottleneck_mentions_solution",
        "direction_not_grounded",
        "excluded_direction_not_grounded",
        "missing_direction_disposition",
        "invalid_direction_disposition",
        "departed_without_reason",
        "old_method_lineage",
    }
)


def eval_ideation_contract(case: Dict[str, Any]) -> Dict[str, Any]:
    lineage = tuple(
        MethodLineageNode(
            name=str(item.get("name") or ""),
            age_years=item.get("age_years"),
            provenance=str(item.get("provenance") or ""),
        )
        for item in case.get("method_lineage") or ()
    )
    disposition_raw = case.get("user_direction_disposition")
    disposition = (
        UserDirectionDisposition(
            verdict=str(disposition_raw.get("verdict") or ""),
            reason=str(disposition_raw.get("reason") or ""),
        )
        if isinstance(disposition_raw, dict)
        else None
    )
    brief = RQBrief(
        research_question=str(case.get("research_question") or "RQ"),
        hypotheses=(),
        key_concepts=(),
        method_hints=(),
        seed_literature=(),
        user_intent="exploratory",
        bottleneck_statement=str(case.get("bottleneck_statement") or ""),
        method_lineage=lineage,
        user_direction=str(case.get("user_direction") or ""),
        excluded_direction=str(case.get("excluded_direction") or ""),
        user_direction_disposition=disposition,
    )
    report = evaluate_brief_quality(brief, str(case.get("source_text") or ""))
    return {
        "codes": [
            issue.code for issue in report.issues if issue.code in _CONTRACT_CODES
        ],
        "blocking": report.blocking,
    }


def eval_citation_format(case: Dict[str, Any]) -> Dict[str, Any]:
    op = str(case.get("op") or "")
    papers = [_paper_from_case(item) for item in case.get("papers") or ()]
    if op == "latex":
        bundle = render_latex_bundle(
            str(case.get("draft") or ""),
            papers,
            style=str(case.get("style") or "apa"),
        )
        return {
            "bib_keys": bundle["bib_keys"],
            "unknown_keys": bundle["unknown_keys"],
            "tex_has_cite": "\\cite{" in bundle["tex"],
            "tex_has_filecontents": "filecontents*" in bundle["tex"],
            "bib_has_article": "@article{" in bundle["bib"],
        }
    formatted = format_draft_with_references(
        str(case.get("draft") or ""), papers, str(case.get("style") or "apa")
    )
    return {
        "style": formatted.style,
        "references": list(formatted.references),
        "cited_keys": list(formatted.cited_keys),
        "unknown_keys": list(formatted.unknown_keys),
    }


EXT_EXPECTED_KEYS: Dict[str, frozenset] = {
    "citation_verification": frozenset(
        {
            "similarity",
            "matched",
            "title_exact",
            "first_author_match",
            "year_match",
            "status",
            "lookup_verified",
            "reasons",
        }
    ),
    "prisma_dual": frozenset(
        {
            "decisions",
            "reasons",
            "flow",
            "n",
            "observed_agreement",
            "kappa",
            "pabak",
            "seed",
            "requested",
            "excluded_total",
            "selected",
            "pairs",
        }
    ),
    "ideation_contract": frozenset({"codes", "blocking"}),
    "citation_format": frozenset(
        {
            "style",
            "references",
            "cited_keys",
            "unknown_keys",
            "tex_has_cite",
            "tex_has_filecontents",
            "bib_has_article",
            "bib_keys",
        }
    ),
    "literature_kernel": frozenset(
        {
            "busy",
            "released",
            "takeovers",
            "held_token",
            "stale",
            "next_stage",
            "needs_work",
        }
    ),
    "literature_auto": frozenset(
        {"codes", "kinds", "stopped_reason", "next_stage", "llm_calls"}
    ),
    "source_pool": frozenset(
        {
            "paper_keys",
            "aliases",
            "fact_count",
            "duplicate_reasons",
            "mapped_phase",
            "aligned",
            "current_phase",
            "hint_titles",
            "hint_ids",
        }
    ),
    "measurement": frozenset(
        {
            "status",
            "families",
            "replicates",
            "agreement",
            "valid",
            "errors",
            "reason",
        }
    ),
    "citation_metrics": frozenset(
        {"precision", "recall", "f1", "missing_p0", "p0_recall"}
    ),
    "sxs_eval": frozenset({"winner", "position_bias", "consistent", "has_error"}),
    "perspective_queries": frozenset(
        {"personas", "words", "has_omit", "contains", "absent", "urls"}
    ),
    "figure_trace": frozenset(
        {"count", "codes", "severities", "ok", "blocking", "advisory"}
    ),
    "presentation_qa": frozenset({"band", "font_pt"}),
    "patent_line": frozenset(
        {
            "skill",
            "explicit",
            "requires_explicit",
            "pub_numbers",
            "same_class",
            "rounds",
            "top_pub",
            "top_scores",
            "pinned",
            "pub_number",
            "label",
            "verdict",
            "creative_downgrade",
            "first_line",
            "codes",
            "ok",
            "summary",
            "finding_codes",
            "strengths",
            "disclaimer",
            "weak_count",
            "has_header",
            "preserves_old",
            "has_kind_label",
        }
    ),
}


__all__ = [
    "EXT_EXPECTED_KEYS",
    "eval_citation_format",
    "eval_citation_verification",
    "eval_claim_audit",
    "eval_ideation_contract",
    "eval_integrity_gate",
    "eval_novelty_check",
    "eval_prisma_dual",
    "eval_revision_drift",
]
