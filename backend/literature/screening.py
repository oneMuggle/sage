"""系统综述筛选（PRISMA）：确定性纳入/排除 + 流程计数 + 人工覆盖。

输入 = 文献 run 的文献池（``papers.jsonl`` → ``PaperRecord`` 序列）；输出 =
筛查报告（逐条决策 + PRISMA 流程计数），持久化到 run 目录
``prisma_screening.json``。无 LLM，同输入同输出（``generated_at`` 除外）。

判定顺序（每篇去重后文献）：
1. 人工覆盖（``overrides`` 中 ``paper_key`` 命中）→ 按覆盖决策；
2. 年份不在 ``[min_year, max_year]``（缺失年份视为超界）→ 排除 ``year_out_of_range``；
3. 标题+摘要命中 ``exclude_keywords`` → 排除 ``excluded_keyword:<kw>``；
4. ``include_keywords`` 非空且全部未命中 → 排除 ``no_include_keyword``；
5. 否则纳入 ``include``。

去重：按 DOI（小写去空白）优先、其次规范化标题（``\\W`` 去除 + 小写）分组，
保留首条，后续标 ``duplicate``（``duplicate_of`` = 首条 paper_key），计入
``duplicates_removed``。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

PRISMA_FILE = "prisma_screening.json"

DECISION_INCLUDE = "include"
DECISION_EXCLUDE = "exclude"
DECISION_DUPLICATE = "duplicate"

_VALID_OVERRIDE = (DECISION_INCLUDE, DECISION_EXCLUDE)


def _normalize_title(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", (text or "").lower())


def _dedup_doi(paper: Any) -> str:
    """去重用的 DOI 规范化（小写 + 剥离 URL/``doi:`` 前缀；缺 doi 时回退
    ``paper_key`` 的 ``doi:`` 形式），与 ``verify._doi_of`` 的口径一致。"""
    raw = str(getattr(paper, "doi", None) or "").strip()
    if not raw:
        key = str(getattr(paper, "paper_key", "") or "").strip()
        if key.lower().startswith("doi:"):
            raw = key[4:].strip()
    text = raw.lower()
    for prefix in (
        "https://doi.org/",
        "http://doi.org/",
        "https://dx.doi.org/",
        "http://dx.doi.org/",
        "doi:",
    ):
        if text.startswith(prefix):
            text = text[len(prefix):]
    return text.strip()


def _as_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _as_str_tuple(value: Any) -> Tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        items: Sequence[Any] = [value]
    elif isinstance(value, (list, tuple)):  # noqa: UP038 — py38 兼容
        items = value
    else:
        return ()
    return tuple(str(item).strip() for item in items if str(item).strip())


@dataclass(frozen=True)
class ScreeningCriteria:
    """系统综述筛查标准（全部可选；空关键词不设限）。"""

    include_keywords: Tuple[str, ...] = ()
    exclude_keywords: Tuple[str, ...] = ()
    min_year: Optional[int] = None
    max_year: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "include_keywords": list(self.include_keywords),
            "exclude_keywords": list(self.exclude_keywords),
            "min_year": self.min_year,
            "max_year": self.max_year,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> ScreeningCriteria:
        data = raw if isinstance(raw, dict) else {}
        return cls(
            include_keywords=_as_str_tuple(data.get("include_keywords")),
            exclude_keywords=_as_str_tuple(data.get("exclude_keywords")),
            min_year=_as_int(data.get("min_year")),
            max_year=_as_int(data.get("max_year")),
        )


@dataclass(frozen=True)
class OverrideDecision:
    """人工覆盖决策（include | exclude）。"""

    paper_key: str
    decision: str
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "paper_key": self.paper_key,
            "decision": self.decision,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> OverrideDecision:
        data = raw if isinstance(raw, dict) else {}
        return cls(
            paper_key=str(data.get("paper_key") or "").strip(),
            decision=str(data.get("decision") or "").strip().lower(),
            reason=str(data.get("reason") or ""),
        )


def _paper_year(paper: Any) -> Optional[int]:
    raw = str(getattr(paper, "year", None) or "").strip()
    match = re.search(r"\d{4}", raw)
    return int(match.group(0)) if match else None


def _apply_criteria(paper: Any, criteria: ScreeningCriteria) -> Tuple[str, str]:
    year = _paper_year(paper)
    if criteria.min_year is not None and (year is None or year < criteria.min_year):
        return DECISION_EXCLUDE, "year_out_of_range"
    if criteria.max_year is not None and (year is None or year > criteria.max_year):
        return DECISION_EXCLUDE, "year_out_of_range"
    haystack = " ".join(
        [
            str(getattr(paper, "title", "") or ""),
            str(getattr(paper, "abstract", "") or ""),
        ]
    ).lower()
    for keyword in criteria.exclude_keywords:
        if keyword.lower() in haystack:
            return DECISION_EXCLUDE, f"excluded_keyword:{keyword}"
    includes = [kw.lower() for kw in criteria.include_keywords if kw]
    if includes and not any(kw in haystack for kw in includes):
        return DECISION_EXCLUDE, "no_include_keyword"
    return DECISION_INCLUDE, "included"


def screen_papers(
    papers: Sequence[Any],
    criteria: Optional[ScreeningCriteria] = None,
    overrides: Sequence[OverrideDecision] = (),
) -> Dict[str, Any]:
    """对文献序列做确定性 PRISMA 筛选，返回可 JSON 序列化的报告字典。"""
    criteria = criteria or ScreeningCriteria()
    normalized_overrides: List[OverrideDecision] = []
    override_map: Dict[str, OverrideDecision] = {}
    for raw in overrides or ():
        override = (
            raw if isinstance(raw, OverrideDecision) else OverrideDecision.from_dict(raw)
        )
        if not override.paper_key:
            continue
        if override.decision not in _VALID_OVERRIDE:
            raise ValueError(
                f"非法人工覆盖决策: {override.decision!r}（可选: include / exclude）"
            )
        normalized_overrides.append(override)
        override_map[override.paper_key] = override

    seen_doi: Dict[str, str] = {}
    seen_title: Dict[str, str] = {}
    items: List[Dict[str, Any]] = []
    duplicate_count = 0
    excluded_count = 0
    included_count = 0
    reasons: Dict[str, int] = {}

    for paper in papers or ():
        paper_key = str(getattr(paper, "paper_key", "") or "")
        title = str(getattr(paper, "title", "") or "")
        year = getattr(paper, "year", None)
        doi = _dedup_doi(paper)
        title_key = _normalize_title(title)

        duplicate_of: Optional[str] = None
        if doi and doi in seen_doi:
            duplicate_of = seen_doi[doi]
        elif title_key and title_key in seen_title:
            duplicate_of = seen_title[title_key]
        if duplicate_of is not None:
            duplicate_count += 1
            # 传递性去重：重复条目携带的其余键也归并到规范首条，
            # 后续记录按任一键都能命中（如预印本与正式版各有 DOI/标题）。
            if doi:
                seen_doi.setdefault(doi, duplicate_of)
            if title_key:
                seen_title.setdefault(title_key, duplicate_of)
            items.append(
                {
                    "paper_key": paper_key,
                    "title": title,
                    "year": year,
                    "decision": DECISION_DUPLICATE,
                    "reason": "duplicate",
                    "duplicate_of": duplicate_of,
                }
            )
            continue
        if doi:
            seen_doi.setdefault(doi, paper_key)
        if title_key:
            seen_title.setdefault(title_key, paper_key)

        override = override_map.get(paper_key)
        if override is not None:
            decision = override.decision
            reason = override.reason or f"manual:{decision}"
        else:
            decision, reason = _apply_criteria(paper, criteria)

        if decision == DECISION_INCLUDE:
            included_count += 1
        else:
            excluded_count += 1
            reasons[reason] = reasons.get(reason, 0) + 1
        items.append(
            {
                "paper_key": paper_key,
                "title": title,
                "year": year,
                "decision": decision,
                "reason": reason,
                "duplicate_of": None,
            }
        )

    flow = {
        "records_identified": len(items),
        "duplicates_removed": duplicate_count,
        "records_screened": len(items) - duplicate_count,
        "records_excluded": excluded_count,
        "exclusion_reasons": dict(sorted(reasons.items())),
        "studies_included": included_count,
    }
    return {
        "criteria": criteria.to_dict(),
        "overrides": [override.to_dict() for override in normalized_overrides],
        "flow": flow,
        "items": items,
        "generated_at": datetime.now(timezone.utc).isoformat(),  # noqa: UP017 — py38 兼容
    }


def persist_report(run_dir: Path, report: Dict[str, Any]) -> Path:
    """把筛查报告写入 ``<run_dir>/prisma_screening.json``。"""
    path = Path(run_dir) / PRISMA_FILE
    path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path


def load_report(run_dir: Path) -> Optional[Dict[str, Any]]:
    """读取已落盘的筛查报告；不存在返回 None；损坏抛 ValueError。"""
    path = Path(run_dir) / PRISMA_FILE
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


__all__ = [
    "DECISION_DUPLICATE",
    "DECISION_EXCLUDE",
    "DECISION_INCLUDE",
    "OverrideDecision",
    "PRISMA_FILE",
    "ScreeningCriteria",
    "load_report",
    "persist_report",
    "screen_papers",
]
