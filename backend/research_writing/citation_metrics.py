# ruff: noqa: UP006, UP007, UP035, UP045
"""引用指标：citation F1（P0 必引 / P1 建议引）（P2-2 ②）。

对标 PaperOrchestra ``autoraters/citation_f1.py``：

- ``gold_keys`` = 该节应当引用的相关文献（sage 语境 = ``SectionPlan.source_keys``）；
- ``p0_keys`` = 必须引用的高优先文献（baseline / dataset / metric 等）——
  未引用记入 ``missing_p0``（anti-inflation：不许靠大量凑引用掩盖漏引）；
- precision = |cited ∩ gold| / |cited|；recall = |cited ∩ gold| / |gold|；
  F1 = 2PR/(P+R)（零除 → 0.0）；
- ``p0_recall`` = |p0 ∩ cited| / |p0|（p0 为空 → 1.0，不虚报惩罚）。

纯函数，不读写文件；引用提取复用 ``section_writer.extract_citation_keys``。

typing 一律 Py3.8 原生形态（``Dict`` / ``Iterable`` / ``Sequence``）。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Set

from backend.research_writing.section_writer import extract_citation_keys

P0_REQUIRED_KINDS = ("baseline", "dataset", "metric")


def _to_set(keys: Iterable[Any]) -> Set[str]:
    if keys is None:
        return set()
    return {str(key).strip() for key in keys if str(key).strip()}


def citation_f1(
    cited_keys: Iterable[Any],
    gold_keys: Iterable[Any],
    p0_keys: Iterable[Any] = (),
) -> Dict[str, Any]:
    """计算 citation precision / recall / F1 与 P0 必引召回。"""
    cited = _to_set(cited_keys)
    gold = _to_set(gold_keys)
    p0 = _to_set(p0_keys)
    hit = cited & gold
    precision = len(hit) / len(cited) if cited else 0.0
    recall = len(hit) / len(gold) if gold else 0.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if (precision + recall) > 0
        else 0.0
    )
    missing_p0 = sorted(p0 - cited)
    p0_recall = (len(p0 & cited) / len(p0)) if p0 else 1.0
    return {
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "missing_p0": missing_p0,
        "p0_recall": round(p0_recall, 4),
        "cited_count": len(cited),
        "gold_count": len(gold),
    }


def citation_f1_from_text(
    text: str,
    gold_keys: Iterable[Any],
    p0_keys: Iterable[Any] = (),
) -> Dict[str, Any]:
    """从草稿正文提取 ``[cite:key]`` 后计算 citation F1。"""
    return citation_f1(extract_citation_keys(text or ""), gold_keys, p0_keys)


__all__ = [
    "P0_REQUIRED_KINDS",
    "citation_f1",
    "citation_f1_from_text",
]
