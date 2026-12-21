"""PRISMA 双人盲筛 QC（对标 ARS sr-screener）。

在单遍确定性筛查（``screening.py``）之上的系统综述信度层，全部纯函数、无 LLM：

- :func:`merge_dual_decisions`：两位筛选人的独立决策合并——一致（include/exclude）
  定案；分歧或任一侧缺失 → ``unclear`` 待裁定（**无静默默认**，缺字段绝不填 exclude）；
- :func:`agreement_metrics`：配对信度三报——观察一致率 po / Cohen's kappa /
  PABAK（极端 prevalence 时三者并报；pe=1 时 kappa 不可估 → None）；
- :func:`select_qc_sample`：对已排除条目做可复现 QC 抽样（默认 ≥20，seed 固定）；
- :func:`near_miss_items`：排除但命中纳入关键词的边界条目（人工复核候选）；
- :func:`build_dual_report`：合并 + 信度 + QC 样本 + near-miss + 人工覆盖
  （保留 ``pre_override``）+ amendment log 透传。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Tuple``）。
"""

from __future__ import annotations

import random
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .screening import (
    DECISION_EXCLUDE,
    DECISION_INCLUDE,
    OverrideDecision,
    ScreeningCriteria,
)

DUAL_FILE = "prisma_dual_screen.json"
DECISION_UNCLEAR = "unclear"
VALID_SCREEN_DECISIONS: Tuple[str, ...] = (
    DECISION_INCLUDE,
    DECISION_EXCLUDE,
    DECISION_UNCLEAR,
)
DEFAULT_QC_SIZE = 20
DEFAULT_QC_SEED = 42
_RATE_DIGITS = 4


def normalize_decisions(raw: Sequence[Any]) -> Dict[str, Dict[str, str]]:
    """归一化单侧筛选决策为 ``{paper_key: {"decision", "reason"}}``。

    接受 dict 列表（``{paper_key, decision, reason/code/why}``）或
    ``{paper_key: decision}`` 映射；非法决策抛 ValueError。
    """
    result: Dict[str, Dict[str, str]] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            paper_key = str(key).strip()
            if not paper_key:
                continue
            decision = str(value or "").strip().lower()
            if decision not in VALID_SCREEN_DECISIONS:
                raise ValueError(
                    f"非法筛选决策: {decision!r}（可选: {' / '.join(VALID_SCREEN_DECISIONS)}）"
                )
            result[paper_key] = {"decision": decision, "reason": ""}
        return result
    for item in raw or ():
        if not isinstance(item, dict):
            continue
        paper_key = str(item.get("paper_key") or "").strip()
        if not paper_key:
            continue
        decision = str(item.get("decision") or "").strip().lower()
        if decision not in VALID_SCREEN_DECISIONS:
            raise ValueError(
                f"非法筛选决策: {decision!r}（可选: {' / '.join(VALID_SCREEN_DECISIONS)}）"
            )
        reason = item.get("reason") or item.get("code") or item.get("why") or ""
        result[paper_key] = {"decision": decision, "reason": str(reason)}
    return result


def merge_dual_decisions(
    papers: Sequence[Any],
    decisions_a: Dict[str, Dict[str, str]],
    decisions_b: Dict[str, Dict[str, str]],
) -> Dict[str, Any]:
    """合并两侧筛选决策：一致定案，分歧/缺侧 → unclear（待裁定，无静默默认）。"""
    items: List[Dict[str, Any]] = []
    agreed_include = agreed_exclude = unclear = 0
    for paper in papers or ():
        paper_key = str(getattr(paper, "paper_key", "") or "")
        title = str(getattr(paper, "title", "") or "")
        year = getattr(paper, "year", None)
        side_a = decisions_a.get(paper_key)
        side_b = decisions_b.get(paper_key)
        if side_a is None or side_b is None:
            decision = DECISION_UNCLEAR
            missing = ("a" if side_a is None else "") + (
                "b" if side_b is None else ""
            )
            reason = f"missing_screen:{missing}"
            unclear += 1
        elif side_a["decision"] == side_b["decision"] and side_a["decision"] in (
            DECISION_INCLUDE,
            DECISION_EXCLUDE,
        ):
            decision = side_a["decision"]
            reason = side_a["reason"] or side_b["reason"] or "agreed"
            if decision == DECISION_INCLUDE:
                agreed_include += 1
            else:
                agreed_exclude += 1
        else:
            decision = DECISION_UNCLEAR
            if (
                side_a["decision"] == DECISION_UNCLEAR
                and side_b["decision"] == DECISION_UNCLEAR
            ):
                reason = "both_unclear"
            else:
                reason = "disagreement"
            unclear += 1
        items.append(
            {
                "paper_key": paper_key,
                "title": title,
                "year": year,
                "decision": decision,
                "reason": reason,
                "screen_a": side_a,
                "screen_b": side_b,
                "pre_override": None,
                "override": False,
            }
        )
    flow = {
        "records_screened": len(items),
        "agreed_include": agreed_include,
        "agreed_exclude": agreed_exclude,
        "unclear": unclear,
        "pending_adjudication": unclear,
    }
    return {"items": items, "flow": flow}


def _round(value: float) -> float:
    return round(value, _RATE_DIGITS)


def agreement_metrics(
    decisions_a: Dict[str, Dict[str, str]],
    decisions_b: Dict[str, Dict[str, str]],
) -> Dict[str, Any]:
    """配对信度：po / Cohen's kappa / PABAK（仅统计两侧都已给出 include/exclude 的条目）。

    极端 prevalence 时 kappa 可能很低而 PABAK 很稳——三者并报（ARS sr-screener 口径）；
    pe == 1（一侧全同向）时 kappa 不可估 → None。
    """
    keys = [
        key
        for key in decisions_a
        if key in decisions_b
        and decisions_a[key]["decision"] in (DECISION_INCLUDE, DECISION_EXCLUDE)
        and decisions_b[key]["decision"] in (DECISION_INCLUDE, DECISION_EXCLUDE)
    ]
    n = len(keys)
    if n == 0:
        return {
            "n": 0,
            "observed_agreement": None,
            "expected_agreement": None,
            "kappa": None,
            "pabak": None,
            "prevalence_extreme": False,
        }
    a_include = sum(
        1 for key in keys if decisions_a[key]["decision"] == DECISION_INCLUDE
    )
    b_include = sum(
        1 for key in keys if decisions_b[key]["decision"] == DECISION_INCLUDE
    )
    agree = sum(
        1
        for key in keys
        if decisions_a[key]["decision"] == decisions_b[key]["decision"]
    )
    po = agree / n
    p_a = a_include / n
    p_b = b_include / n
    pe = p_a * p_b + (1 - p_a) * (1 - p_b)
    kappa: Optional[float] = None
    if abs(1 - pe) > 1e-9:
        kappa = _round((po - pe) / (1 - pe))
    return {
        "n": n,
        "observed_agreement": _round(po),
        "expected_agreement": _round(pe),
        "kappa": kappa,
        "pabak": _round(2 * po - 1),
        "prevalence_extreme": bool(abs(1 - pe) <= 1e-9),
    }


def select_qc_sample(
    items: Sequence[Dict[str, Any]],
    size: int = DEFAULT_QC_SIZE,
    seed: int = DEFAULT_QC_SEED,
) -> Dict[str, Any]:
    """对已排除条目做可复现 QC 抽样（默认至少 20 条、seed 固定）。"""
    excluded = sorted(
        (item for item in items if item.get("decision") == DECISION_EXCLUDE),
        key=lambda item: str(item.get("paper_key") or ""),
    )
    count = min(max(0, int(size)), len(excluded))
    rng = random.Random(int(seed))
    picked = rng.sample(excluded, count) if count else []
    return {
        "seed": int(seed),
        "requested": int(size),
        "excluded_total": len(excluded),
        "selected": [str(item.get("paper_key") or "") for item in picked],
    }


def _haystack(paper: Any) -> str:
    return " ".join(
        [
            str(getattr(paper, "title", "") or ""),
            str(getattr(paper, "abstract", "") or ""),
        ]
    ).lower()


def near_miss_items(
    items: Sequence[Dict[str, Any]],
    papers: Sequence[Any],
    criteria: ScreeningCriteria,
) -> List[Dict[str, str]]:
    """边界条目：被排除但同时命中纳入关键词（人工复核候选，对标 near-miss 盲查）。"""
    include_terms = [kw.lower() for kw in criteria.include_keywords if kw]
    if not include_terms:
        return []
    haystacks = {
        str(getattr(paper, "paper_key", "") or ""): _haystack(paper)
        for paper in papers or ()
    }
    findings: List[Dict[str, str]] = []
    for item in items or ():
        if item.get("decision") != DECISION_EXCLUDE:
            continue
        paper_key = str(item.get("paper_key") or "")
        text = haystacks.get(paper_key, "")
        for term in include_terms:
            if term in text:
                findings.append(
                    {
                        "paper_key": paper_key,
                        "reason": str(item.get("reason") or ""),
                        "matched_include_keyword": term,
                    }
                )
                break
    return findings


def apply_dual_overrides(
    items: List[Dict[str, Any]], overrides: Sequence[OverrideDecision]
) -> List[Dict[str, Any]]:
    """应用人工覆盖（可覆盖任意条目，含已一致项）；原决策保留在 ``pre_override``。

    覆盖决策必须是 include / exclude，否则抛 ValueError（与 ``screen_papers`` 同口径）。
    """
    override_map: Dict[str, OverrideDecision] = {}
    for override in overrides or ():
        if not override.paper_key:
            continue
        if override.decision not in (DECISION_INCLUDE, DECISION_EXCLUDE):
            raise ValueError(
                f"非法人工覆盖决策: {override.decision!r}（可选: include / exclude）"
            )
        override_map[override.paper_key] = override
    for item in items:
        override = override_map.get(str(item.get("paper_key") or ""))
        if override is None:
            continue
        if item.get("pre_override") is None:
            item["pre_override"] = item["decision"]
        item["decision"] = override.decision
        item["reason"] = override.reason or f"manual:{override.decision}"
        item["override"] = True
    return items


def build_dual_report(
    papers: Sequence[Any],
    criteria: ScreeningCriteria,
    decisions_a_raw: Sequence[Any],
    decisions_b_raw: Sequence[Any],
    *,
    overrides: Sequence[OverrideDecision] = (),
    qc_size: int = DEFAULT_QC_SIZE,
    seed: int = DEFAULT_QC_SEED,
    amendments: Sequence[Dict[str, Any]] = (),
) -> Dict[str, Any]:
    """组装双人盲筛报告：合并 + 信度 + QC 样本 + near-miss + 覆盖 + amendment log。"""
    decisions_a = normalize_decisions(decisions_a_raw)
    decisions_b = normalize_decisions(decisions_b_raw)
    merged = merge_dual_decisions(papers, decisions_a, decisions_b)
    items = apply_dual_overrides(merged["items"], overrides)
    flow = dict(merged["flow"])
    flow["overridden"] = sum(1 for item in items if item.get("override"))
    flow["unclear_after_override"] = sum(
        1 for item in items if item["decision"] == DECISION_UNCLEAR
    )
    flow["included"] = sum(1 for item in items if item["decision"] == DECISION_INCLUDE)
    flow["excluded"] = sum(1 for item in items if item["decision"] == DECISION_EXCLUDE)
    return {
        "criteria": criteria.to_dict(),
        "items": items,
        "flow": flow,
        "agreement": agreement_metrics(decisions_a, decisions_b),
        "qc_sample": select_qc_sample(items, size=qc_size, seed=seed),
        "near_miss": near_miss_items(items, papers, criteria),
        "amendments": [dict(item) for item in amendments or ()],
        "generated_at": datetime.now(timezone.utc).isoformat(),  # noqa: UP017 — py38 兼容
    }


__all__ = [
    "DECISION_UNCLEAR",
    "DEFAULT_QC_SEED",
    "DEFAULT_QC_SIZE",
    "DUAL_FILE",
    "VALID_SCREEN_DECISIONS",
    "agreement_metrics",
    "apply_dual_overrides",
    "build_dual_report",
    "merge_dual_decisions",
    "near_miss_items",
    "normalize_decisions",
    "select_qc_sample",
]
