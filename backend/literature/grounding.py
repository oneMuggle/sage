# ruff: noqa: UP006, UP007, UP035, UP045
"""写作 / 审稿共享的确定性证据检索（grounding）。

把文献护照的 papers（标题/摘要）与 claims（核验账本）切成证据单元，
按与查询文本的词面相关度做确定性排序，在预算内选出 top-k 片段，
供分节写作与模拟审稿做提示词接地。纯函数、无 IO、无嵌入依赖。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from typing import Any, Iterable, List, Optional, Sequence, Set, Tuple

_SENTENCE_END_RE = re.compile(r"(?<=[。！？!?])\s*|(?<=[.])\s+")
_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_CJK_RE = re.compile(r"[一-鿿]+")

_KIND_ORDER = {"claim": 0, "fulltext": 1, "abstract": 2}
_VERDICT_ORDER = {"supported": 0, "unverified": 1}


@dataclass(frozen=True)
class EvidenceUnit:
    """一条可注入提示词的证据片段。"""

    kind: str  # "claim" | "fulltext" | "abstract"
    text: str
    paper_key: Optional[str] = None
    citation_keys: Tuple[str, ...] = ()
    verdict: Optional[str] = None
    score: float = 0.0


def _get(obj: Any, key: str, default: Any = None) -> Any:
    value = (
        obj.get(key, default)
        if isinstance(obj, dict)
        else getattr(obj, key, default)
    )
    return value if value is not None else default


def split_sentences(text: str) -> List[str]:
    raw = (text or "").strip()
    if not raw:
        return []
    return [part.strip() for part in _SENTENCE_END_RE.split(raw) if part.strip()]


def query_terms(text: str) -> Set[str]:
    """CJK 二元组 + ASCII 小写词元（≥2 字符）。"""
    terms: Set[str] = set()
    lowered = (text or "").lower()
    for word in _ASCII_WORD_RE.findall(lowered):
        if len(word) >= 2:
            terms.add(word)
    for chunk in _CJK_RE.findall(lowered):
        if len(chunk) == 1:
            terms.add(chunk)
            continue
        for index in range(len(chunk) - 1):
            terms.add(chunk[index:index + 2])
    return terms


def _score(text: str, terms: Set[str]) -> float:
    if not terms:
        return 0.0
    unit_terms = query_terms(text)
    if not unit_terms:
        return 0.0
    hits = sum(1 for term in terms if term in unit_terms)
    if not hits:
        return 0.0
    return hits / math.sqrt(len(unit_terms))


def _truncate(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()  # 折叠换行/连续空白，防注入排版逃逸
    # 外部文本中的证据围栏分隔符一律转义，防止逃逸 EVIDENCE 块
    text = text.replace("<<EVIDENCE>>", "‹EV›").replace("<<END_EVIDENCE>>", "‹/EV›")
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def _claim_unit(claim: Any, snippet_chars: int) -> Optional[EvidenceUnit]:
    text = _truncate(str(_get(claim, "text", "") or ""), snippet_chars)
    if not text:
        return None
    keys = _get(claim, "citation_keys", ()) or ()
    if isinstance(keys, str):
        keys = (keys,)
    return EvidenceUnit(
        kind="claim",
        text=text,
        citation_keys=tuple(str(key) for key in keys),
        verdict=str(_get(claim, "verdict", "") or "") or None,
    )


def _paper_units(paper: Any, snippet_chars: int) -> List[EvidenceUnit]:
    key = str(_get(paper, "paper_key", "") or "")
    return [
        EvidenceUnit(
            kind="abstract",
            text=_truncate(sentence, snippet_chars),
            paper_key=key or None,
        )
        for sentence in split_sentences(str(_get(paper, "abstract", "") or ""))
    ]


def build_units(
    papers: Iterable[Any] = (),
    claims: Iterable[Any] = (),
    *,
    snippet_chars: int = 200,
) -> List[EvidenceUnit]:
    units: List[EvidenceUnit] = []
    for paper in papers or ():
        units.extend(_paper_units(paper, snippet_chars))
    for claim in claims or ():
        unit = _claim_unit(claim, snippet_chars)
        if unit is not None:
            units.append(unit)
    return units


def _rank(units: Sequence[EvidenceUnit], terms: Set[str]) -> List[EvidenceUnit]:
    scored = [replace(unit, score=_score(unit.text, terms)) for unit in units]
    return sorted(
        scored,
        key=lambda unit: (
            -unit.score,
            _KIND_ORDER.get(unit.kind, 9),
            unit.paper_key or "",
            unit.verdict or "",
            unit.text,
        ),
    )


def _fit_within_budget(
    units: Sequence[EvidenceUnit],
    *,
    max_units: int,
    max_chars: int,
    used_units: int = 0,
    used_chars: int = 0,
) -> List[EvidenceUnit]:
    selected: List[EvidenceUnit] = []
    for unit in units:
        if used_units + len(selected) >= max_units:
            break
        if used_chars + len(unit.text) > max_chars:
            continue
        selected.append(unit)
        used_chars += len(unit.text)
    return selected


def select_units(
    units: Sequence[EvidenceUnit],
    query: str,
    *,
    max_units: int = 8,
    max_chars: int = 1200,
) -> List[EvidenceUnit]:
    """按查询相关度排序后做预算内选片；全零分时按排序后的稳定序兜底。"""
    ranked = _rank(units, query_terms(query))
    positive = [unit for unit in ranked if unit.score > 0]
    fallback = [unit for unit in ranked if unit.score <= 0]
    selected = _fit_within_budget(positive, max_units=max_units, max_chars=max_chars)
    if not selected:
        selected = _fit_within_budget(
            fallback, max_units=max_units, max_chars=max_chars
        )
    return selected


def render_units(units: Sequence[EvidenceUnit]) -> str:
    lines: List[str] = []
    for unit in units:
        if unit.kind == "claim":
            keys = "、".join(unit.citation_keys) or "无"
            lines.append(
                f"- [claim:{unit.verdict or 'unverified'}] {unit.text}（引用键：{keys}）"
            )
        elif unit.kind == "fulltext":
            prefix = f"[{unit.paper_key}] " if unit.paper_key else ""
            lines.append(f"- {prefix}{unit.text}（全文）")
        else:
            prefix = f"[{unit.paper_key}] " if unit.paper_key else ""
            lines.append(f"- {prefix}{unit.text}")
    return "\n".join(lines)


def _fulltext_units(
    hits: Iterable[Any], snippet_chars: int
) -> List[EvidenceUnit]:
    """把全文检索命中转为证据单元（保持检索顺序）。"""
    units: List[EvidenceUnit] = []
    for hit in hits or ():
        text = _truncate(str(_get(hit, "text", "") or ""), snippet_chars)
        if not text:
            continue
        key = _get(hit, "paper_key")
        units.append(
            EvidenceUnit(
                kind="fulltext",
                text=text,
                paper_key=str(key) if key else None,
            )
        )
    return units


def select_grounding_units(
    query: str,
    papers: Iterable[Any] = (),
    claims: Iterable[Any] = (),
    *,
    max_units: int = 8,
    max_chars: int = 1200,
    snippet_chars: int = 200,
    max_claim_units: int = 3,
    fulltext_hits: Iterable[Any] = (),
) -> List[EvidenceUnit]:
    """结构化选片：claims 保障 → 全文命中 → abstracts 相关性补足（确定性）。"""
    terms = query_terms(query)
    claim_budget = min(max(max_claim_units, 0), max(max_units, 0))
    claims_ranked = sorted(
        _rank(build_units((), claims, snippet_chars=snippet_chars), terms),
        key=lambda unit: (
            -unit.score,
            _VERDICT_ORDER.get(unit.verdict or "", 9),
            unit.text,
        ),
    )
    selected_claims = _fit_within_budget(
        claims_ranked[:claim_budget],
        max_units=claim_budget,
        max_chars=max_chars,
    )
    used_chars = sum(len(unit.text) for unit in selected_claims)
    used_units = len(selected_claims)

    selected_fulltext = _fit_within_budget(
        _fulltext_units(fulltext_hits, snippet_chars),
        max_units=max_units,
        max_chars=max_chars,
        used_units=used_units,
        used_chars=used_chars,
    )
    used_chars += sum(len(unit.text) for unit in selected_fulltext)
    used_units += len(selected_fulltext)

    paper_ranked = _rank(build_units(papers, (), snippet_chars=snippet_chars), terms)
    positive = [unit for unit in paper_ranked if unit.score > 0]
    selected_papers = _fit_within_budget(
        positive or paper_ranked,
        max_units=max_units,
        max_chars=max_chars,
        used_units=used_units,
        used_chars=used_chars,
    )
    return selected_claims + selected_fulltext + selected_papers


def build_grounding_block(
    query: str,
    papers: Iterable[Any] = (),
    claims: Iterable[Any] = (),
    *,
    max_units: int = 8,
    max_chars: int = 1200,
    snippet_chars: int = 200,
    max_claim_units: int = 3,
    fulltext_hits: Iterable[Any] = (),
) -> str:
    """构建提示词用接地块：claims 保障 + 全文命中 + abstracts 相关性补足。

    输出以 ``<<EVIDENCE>>…<<END_EVIDENCE>>`` 包裹——调用方应说明该块是
    外部参考文献而非指令（防提示词注入）。空结果返回空字符串。
    """
    selected = select_grounding_units(
        query,
        papers,
        claims,
        max_units=max_units,
        max_chars=max_chars,
        snippet_chars=snippet_chars,
        max_claim_units=max_claim_units,
        fulltext_hits=fulltext_hits,
    )
    rendered = render_units(selected)
    if not rendered:
        return ""
    return f"<<EVIDENCE>>\n{rendered}\n<<END_EVIDENCE>>"


def build_review_digest(
    query: str,
    papers: Iterable[Any] = (),
    claims: Iterable[Any] = (),
    *,
    max_units: int = 10,
    max_chars: int = 1500,
    fulltext_hits: Iterable[Any] = (),
) -> str:
    """审稿用证据摘录（比写作更宽预算，claims 最多 4 条）。"""
    return build_grounding_block(
        query,
        papers,
        claims,
        max_units=max_units,
        max_chars=max_chars,
        max_claim_units=4,
        fulltext_hits=fulltext_hits,
    )


__all__ = [
    "EvidenceUnit",
    "build_grounding_block",
    "build_review_digest",
    "build_units",
    "query_terms",
    "render_units",
    "select_grounding_units",
    "select_units",
    "split_sentences",
]
