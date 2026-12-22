# ruff: noqa: UP006, UP007, UP035, UP045
"""学术调研来源/事实池统一协议（P2-1 ③）。

sage 现有三处「池」形状互不兼容：

- literature run JSONL（``papers.jsonl`` / ``evidence.jsonl`` / ``claims.jsonl``）；
- research_pipeline 护照语料（``passport_corpus`` → PaperRecord + claims）；
- orchestration 事实账本（``orch_facts`` 表行：text / source / status）。

本模块给出统一的最小协议：``PoolPaper`` / ``PoolFact`` + 三个纯适配器
（literature / passport / orch_facts）+ ``merge_pools``（DOI → 归一标题+年
去重，事实按归一文本去重）+ ``pool_stats``。全部纯函数，不读写文件、
不碰数据库（输入为已加载的行 / 对象）。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional`` / ``Tuple``）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ORIGIN_LITERATURE = "literature_run"
ORIGIN_PASSPORT = "passport"
ORIGIN_ORCH_FACTS = "orch_facts"

_TITLE_JUNK_RE = re.compile(r"[^0-9a-z一-鿿]+")
_DOI_PREFIX_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)


def normalize_title(title: Any) -> str:
    """标题归一：小写 + 非字母数字/CJK 折叠为单空格。"""
    return _TITLE_JUNK_RE.sub(" ", str(title or "").lower()).strip()


def normalize_doi(doi: Any) -> str:
    """DOI 归一：去 doi.org / doi: 前缀，小写去空白。"""
    raw = str(doi or "").strip()
    raw = _DOI_PREFIX_RE.sub("", raw)
    return raw.strip().lower()


def _get(obj: Any, name: str, default: Any = "") -> Any:
    """同时支持 Mapping 与属性对象取值。"""
    value = (
        obj.get(name, default)
        if isinstance(obj, dict)
        else getattr(obj, name, default)
    )
    return default if value is None else value


@dataclass(frozen=True)
class PoolPaper:
    """统一文献条目（跨来源）。"""

    key: str
    title: str
    authors: Tuple[str, ...] = ()
    year: str = ""
    venue: str = ""
    doi: str = ""
    url: str = ""
    origin: str = ""
    aliases: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "title": self.title,
            "authors": list(self.authors),
            "year": self.year,
            "venue": self.venue,
            "doi": self.doi,
            "url": self.url,
            "origin": self.origin,
            "aliases": list(self.aliases),
        }


@dataclass(frozen=True)
class PoolFact:
    """统一事实条目（orch_facts 形状）。"""

    text: str
    source: str = ""
    status: str = "active"
    origin: str = ORIGIN_ORCH_FACTS

    def to_dict(self) -> Dict[str, Any]:
        return {
            "text": self.text,
            "source": self.source,
            "status": self.status,
            "origin": self.origin,
        }


def _paper_from_raw(raw: Any, origin: str, origin_prefix: str) -> Optional[PoolPaper]:
    key = str(_get(raw, "paper_key") or _get(raw, "key") or "").strip()
    title = str(_get(raw, "title") or "").strip()
    if not key and not title:
        return None
    if not key:
        key = normalize_title(title)[:64]
    authors_raw = _get(raw, "authors", ())
    if isinstance(authors_raw, str):
        authors: Tuple[str, ...] = (
            (authors_raw.strip(),) if authors_raw.strip() else ()
        )
    else:
        authors = tuple(
            str(a).strip() for a in (authors_raw or ()) if str(a).strip()
        )
    year = _get(raw, "year")
    return PoolPaper(
        key=f"{origin_prefix}:{key}",
        title=title,
        authors=authors,
        year=str(year).strip() if year is not None else "",
        venue=str(_get(raw, "venue") or "").strip(),
        doi=normalize_doi(_get(raw, "doi")),
        url=str(_get(raw, "url") or "").strip(),
        origin=origin,
        aliases=(key,),
    )


def pool_from_literature_papers(
    papers: Sequence[Any], origin: str = ORIGIN_LITERATURE,
) -> Tuple[PoolPaper, ...]:
    """literature run ``papers.jsonl`` 行（dict 或 PaperRecord）→ 统一池。"""
    out: List[PoolPaper] = []
    for raw in papers or ():
        paper = _paper_from_raw(raw, origin, "lit")
        if paper is not None:
            out.append(paper)
    return tuple(out)


def pool_from_passport_papers(
    papers: Sequence[Any], origin: str = ORIGIN_PASSPORT,
) -> Tuple[PoolPaper, ...]:
    """护照语料（``passport_corpus`` 的 papers）→ 统一池。"""
    out: List[PoolPaper] = []
    for raw in papers or ():
        paper = _paper_from_raw(raw, origin, "pp")
        if paper is not None:
            out.append(paper)
    return tuple(out)


def pool_from_orch_facts(
    facts: Sequence[Any], origin: str = ORIGIN_ORCH_FACTS,
) -> Tuple[PoolFact, ...]:
    """orchestration ``orch_facts`` 行 → 统一事实池。"""
    out: List[PoolFact] = []
    for raw in facts or ():
        text = str(_get(raw, "text") or _get(raw, "content") or "").strip()
        if not text:
            continue
        out.append(
            PoolFact(
                text=text,
                source=str(_get(raw, "source") or "").strip(),
                status=str(_get(raw, "status") or "active").strip() or "active",
                origin=origin,
            )
        )
    return tuple(out)


def _with_aliases(paper: PoolPaper, extra: Tuple[str, ...]) -> PoolPaper:
    return PoolPaper(
        key=paper.key,
        title=paper.title,
        authors=paper.authors,
        year=paper.year,
        venue=paper.venue,
        doi=paper.doi,
        url=paper.url,
        origin=paper.origin,
        aliases=tuple(dict.fromkeys(paper.aliases + extra)),
    )


def _dedupe_papers(
    papers: Iterable[PoolPaper],
) -> Tuple[List[PoolPaper], List[Dict[str, str]]]:
    merged: List[PoolPaper] = []
    dupes: List[Dict[str, str]] = []
    by_doi: Dict[str, int] = {}
    by_title: Dict[Tuple[str, str], int] = {}
    for paper in papers:
        if paper.doi and paper.doi in by_doi:
            idx = by_doi[paper.doi]
            kept = merged[idx]
            merged[idx] = _with_aliases(kept, paper.aliases)
            # 被 DOI 去重丢弃的条目，其标题/年份也登记（后续无 DOI 的同题录仍可去重）。
            if kept.title:
                by_title.setdefault((normalize_title(kept.title), kept.year), idx)
            if paper.title:
                by_title.setdefault((normalize_title(paper.title), paper.year), idx)
            dupes.append({"kept": kept.key, "dropped": paper.key, "reason": "doi"})
            continue
        title_key = (normalize_title(paper.title), paper.year)
        if paper.title and title_key in by_title:
            idx = by_title[title_key]
            kept = merged[idx]
            merged[idx] = _with_aliases(kept, paper.aliases)
            dupes.append(
                {"kept": kept.key, "dropped": paper.key, "reason": "title_year"}
            )
            continue
        if paper.doi:
            by_doi[paper.doi] = len(merged)
        if paper.title:
            by_title.setdefault(title_key, len(merged))
        merged.append(paper)
    return merged, dupes


def merge_pools(*pools: Sequence[Any]) -> Dict[str, Any]:
    """合并多个池：papers 按 DOI → 归一(标题, 年) 去重；facts 按归一文本去重。

    返回 ``{"papers": [PoolPaper...], "facts": [PoolFact...], "duplicates": [...]}``。
    非 ``PoolPaper``/``PoolFact`` 元素被忽略。
    """
    papers: List[PoolPaper] = []
    facts: List[PoolFact] = []
    for pool in pools:
        for item in pool or ():
            if isinstance(item, PoolPaper):
                papers.append(item)
            elif isinstance(item, PoolFact):
                facts.append(item)
    merged_papers, dupes = _dedupe_papers(papers)
    seen_facts = set()
    merged_facts: List[PoolFact] = []
    for fact in facts:
        text_key = normalize_title(fact.text)
        if text_key in seen_facts:
            dupes.append(
                {
                    "kept": text_key[:40],
                    "dropped": text_key[:40],
                    "reason": "fact_text",
                }
            )
            continue
        seen_facts.add(text_key)
        merged_facts.append(fact)
    return {"papers": merged_papers, "facts": merged_facts, "duplicates": dupes}


def pool_stats(papers: Sequence[PoolPaper], facts: Sequence[PoolFact]) -> Dict[str, Any]:
    """池概览：总数 + 按 origin 计数 + DOI 覆盖率。"""
    paper_origins: Dict[str, int] = {}
    for paper in papers:
        paper_origins[paper.origin] = paper_origins.get(paper.origin, 0) + 1
    fact_origins: Dict[str, int] = {}
    for fact in facts:
        fact_origins[fact.origin] = fact_origins.get(fact.origin, 0) + 1
    with_doi = sum(1 for p in papers if p.doi)
    return {
        "paper_count": len(papers),
        "fact_count": len(facts),
        "paper_origins": paper_origins,
        "fact_origins": fact_origins,
        "papers_with_doi": with_doi,
    }


__all__ = [
    "ORIGIN_LITERATURE",
    "ORIGIN_ORCH_FACTS",
    "ORIGIN_PASSPORT",
    "PoolFact",
    "PoolPaper",
    "merge_pools",
    "normalize_doi",
    "normalize_title",
    "pool_from_literature_papers",
    "pool_from_orch_facts",
    "pool_from_passport_papers",
    "pool_stats",
]
