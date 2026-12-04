"""语义 claim support 摄入（Layer 3b）。

LLM 在 skill 中阅读 `claims.jsonl` 与 `evidence.jsonl`，输出 judgments JSON：

```json
[
  {"claim_id": "c0001", "support": "supported",
   "rationale": "证据 e1 的发现直接支持该句", "evidence_refs": ["e1"],
   "locators": [{"evidence_id": "e1", "locator": "p.5", "quote": "片段原文"}]}
]
```

`support` 取值：`supported` / `flagged` / `unsupported` / `unclear`。
本模块只做确定性校验与合并；语义判断由 LLM 完成。

在此之上追加 **Layer 3c 确定性分级**（见 ``backend.literature.semantics``）：

* 声称 ``supported`` 却给不出可定位引用 → 降级为 ``flagged``（``unlocatable``）；
* 引文与主张方向相反 → 降级为 ``unsupported``（``direction_mismatch``）；
* 引文与主张对不上（范围/限定不符）→ 降级为 ``flagged``（``partial_scope``）。

分级结果以结构化标记 ``[semantic:xxx] [level:xxx]`` 追加到 ``Claim.notes``，
不新增 dataclass 字段，因此 ``claims.jsonl`` 的既有形状保持不变。
"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence, Tuple

from .pipeline_models import Claim, ClaimVerdict
from .semantics import (
    classify_semantic_class,
    level_for_verdict,
    semantic_class_for_verdict,
)

VALID_SUPPORT = frozenset(
    {
        ClaimVerdict.SUPPORTED,
        ClaimVerdict.FLAGGED,
        ClaimVerdict.UNSUPPORTED,
        ClaimVerdict.UNCLEAR,
    }
)

#: 声称 supported 但未给出可定位引用时的语义分类。
SEMANTIC_UNLOCATABLE = "unlocatable"


def _judgment_notes(judgment: Dict[str, Any]) -> str:
    rationale = str(judgment.get("rationale") or "").strip()
    refs = judgment.get("evidence_refs") or []
    ref_text = ", ".join(str(ref) for ref in refs if str(ref).strip())
    parts = []
    if rationale:
        parts.append(rationale)
    if ref_text:
        parts.append(f"证据: {ref_text}")
    return "；".join(parts)


def _extract_locators(judgment: Dict[str, Any]) -> List[Dict[str, Any]]:
    """解析 judgment 的 ``locators`` 字段（缺省视为空列表）。"""
    raw = judgment.get("locators") or []
    if not isinstance(raw, (list, tuple)):  # noqa: UP038 — py38 兼容
        raise ValueError("claim judgment 的 locators 必须是数组")
    result: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("locator 必须是对象")
        evidence_id = str(item.get("evidence_id") or "").strip()
        if not evidence_id:
            raise ValueError("locator 缺少 evidence_id")
        result.append(
            {
                "evidence_id": evidence_id,
                "locator": str(item.get("locator") or "").strip(),
                "quote": str(item.get("quote") or "").strip(),
            }
        )
    return result


def _locator_notes(locators: List[Dict[str, Any]]) -> str:
    """把定位信息渲染成可读片段（让定位信息一并流入 claims.jsonl 的 notes）。"""
    parts = []
    for item in locators:
        label = item["evidence_id"]
        locator = item.get("locator")
        parts.append(f"{label}({locator})" if locator else label)
    return "定位: " + ", ".join(parts) if parts else ""


def _grade_with_locators(
    claim: Claim,
    verdict: str,
    locators: List[Dict[str, Any]],
) -> Tuple[str, str]:
    """对 ``supported`` 判定做确定性分级，返回 ``(verdict, semantic_class)``。"""
    if verdict != ClaimVerdict.SUPPORTED:
        return verdict, semantic_class_for_verdict(verdict)
    if not locators:
        return ClaimVerdict.FLAGGED, SEMANTIC_UNLOCATABLE

    semantic_class = "none"
    for item in locators:
        quote = item.get("quote")
        if not quote:
            # 只给出页码/位置而无原文片段：可定位，但无法做极性比对。
            continue
        classified = classify_semantic_class(claim.text, quote)
        if classified == "direction_mismatch":
            return ClaimVerdict.UNSUPPORTED, classified
        if classified != "none":
            semantic_class = classified
    if semantic_class != "none":
        return ClaimVerdict.FLAGGED, semantic_class
    return ClaimVerdict.SUPPORTED, "none"


def apply_claim_support(
    claims: Sequence[Claim],
    judgments: Sequence[Dict[str, Any]],
) -> List[Claim]:
    """把 LLM 的 claim-support 判定合并进 claims。

    - 未知 claim_id / 非法 support → ValueError；
    - `unresolved` / `unsupported` 的 claim 保持原状（存在性问题优先）；
    - 其余 claim 用 judgment 的 support 覆盖 verdict，并追加 rationale/证据引用；
    - 声称 `supported` 但没有可定位引用 / 引文方向相反 → 确定性降级（Layer 3c）。
    """
    by_id: Dict[str, Dict[str, Any]] = {}
    for judgment in judgments:
        if not isinstance(judgment, dict):
            raise ValueError("claim judgment 必须是对象")
        claim_id = str(judgment.get("claim_id") or "").strip()
        if not claim_id:
            raise ValueError("claim judgment 缺少 claim_id")
        support = str(judgment.get("support") or "").strip().lower()
        if support not in VALID_SUPPORT:
            raise ValueError(
                f"claim {claim_id} 的 support 必须是 {sorted(VALID_SUPPORT)} 之一"
            )
        if claim_id in by_id:
            raise ValueError(f"claim_id 重复: {claim_id}")
        by_id[claim_id] = judgment

    known_ids = {claim.claim_id for claim in claims}
    unknown = sorted(set(by_id) - known_ids)
    if unknown:
        raise ValueError(f"judgment 引用了未知 claim_id: {', '.join(unknown)}")

    result: List[Claim] = []
    for claim in claims:
        judgment = by_id.get(claim.claim_id)
        if judgment is None or claim.verdict in (
            ClaimVerdict.UNRESOLVED,
            ClaimVerdict.UNSUPPORTED,
        ):
            result.append(claim)
            continue
        locators = _extract_locators(judgment)
        verdict, semantic_class = _grade_with_locators(
            claim, str(judgment["support"]), locators
        )
        parts = [
            part
            for part in (
                claim.notes,
                _judgment_notes(judgment),
                _locator_notes(locators),
            )
            if part
        ]
        notes = "；".join(parts)
        marks = f"[semantic:{semantic_class}] [level:{level_for_verdict(verdict)}]"
        notes = f"{notes}；{marks}" if notes else marks
        result.append(
            Claim(
                claim_id=claim.claim_id,
                section=claim.section,
                text=claim.text,
                citation_keys=claim.citation_keys,
                verdict=verdict,
                notes=notes,
                metadata_schema_ok=claim.metadata_schema_ok,
            )
        )
    return result


def summarize_claim_support(claims: Sequence[Claim]) -> Dict[str, Any]:
    """统计 verdict 分布，并在 ``levels`` 键下给出三级语义支撑分布。"""
    summary: Dict[str, int] = {}
    levels: Dict[str, int] = {}
    for claim in claims:
        summary[claim.verdict] = summary.get(claim.verdict, 0) + 1
        level = level_for_verdict(claim.verdict)
        levels[level] = levels.get(level, 0) + 1
    result: Dict[str, Any] = dict(summary)
    result["levels"] = levels
    return result


__all__ = [
    "SEMANTIC_UNLOCATABLE",
    "VALID_SUPPORT",
    "apply_claim_support",
    "summarize_claim_support",
]
