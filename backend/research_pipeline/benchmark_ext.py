"""benchmark 评估器扩展（P0 批次四类新门禁）。

从 ``benchmark.py`` 拆出（架构棘轮：主文件贴近 800 行上限）：

- ``eval_integrity_gate``   —— 完整性门控：阻塞/待裁定/passed 与 override 效果
- ``eval_revision_drift``   —— 修订防漂移：findings/token 守恒/处置状态
- ``eval_claim_audit``      —— claim 级引用审计：分级/未引断言/分层采样
- ``eval_novelty_check``    —— 新颖性核验：overlap/level/词项解析/双通道窗

只调用各模块既有纯函数（不复制逻辑）。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict

from backend.research_ideation.novelty_check import (
    CollisionCandidate,
    NoveltyQueryTerms,
    compute_level,
    filter_and_score,
    level_label,
    parse_query_terms,
    score_overlap,
)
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


__all__ = [
    "eval_claim_audit",
    "eval_integrity_gate",
    "eval_novelty_check",
    "eval_revision_drift",
]
