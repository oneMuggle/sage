"""参考文献列表与引文格式（APA / IEEE）——纯函数、无 LLM。

写作稿正文使用 ``[cite:paper_key]`` 标记引用；导出时按所选样式把标记
替换为可读引文，并在文末追加 ``## References`` 参考文献列表。

限定说明：文献池的 ``authors`` 是自由字符串（无结构化姓名/缩写），
因此 APA/IEEE 采用确定性简化——作者原样拼接，正文引文取姓氏启发式
（最后一个空白分隔词；含逗号时取逗号前部分）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

CITATION_RE = re.compile(r"\[cite:([A-Za-z0-9_-]+)\]")
#: 连续引用组（标记间可含空白，但不吞掉组尾空白）：[cite:a] [cite:b]
CITATION_RUN_RE = re.compile(
    r"\[cite:[A-Za-z0-9_-]+\](?:\s*\[cite:[A-Za-z0-9_-]+\])*"
)

SUPPORTED_STYLES: Tuple[str, ...] = ("apa", "ieee", "gbt7714")
REFERENCES_HEADING = "## References"


@dataclass(frozen=True)
class FormattedDraft:
    """导出用格式化结果：正文（含文末参考文献）+ 结构化的引用信息。"""

    text: str
    references: Tuple[str, ...]
    cited_keys: Tuple[str, ...]
    unknown_keys: Tuple[str, ...]
    style: str


def normalize_citation_style(style: Optional[str]) -> str:
    """规范化引文样式；未知样式抛 ``ValueError``。"""
    normalized = (style or "apa").strip().lower()
    if normalized not in SUPPORTED_STYLES:
        raise ValueError(
            f"不支持的引文格式: {style!r}（可选: {', '.join(SUPPORTED_STYLES)}）"
        )
    return normalized


def _field(paper: Any, name: str, default: Any = None) -> Any:
    if isinstance(paper, dict):
        return paper.get(name, default)
    return getattr(paper, name, default)


def _author_list(paper: Any) -> List[str]:
    raw = _field(paper, "authors") or ()
    return [str(author).strip() for author in raw if str(author).strip()]


def _author_surname(author: str) -> str:
    text = (author or "").strip()
    if not text:
        return ""
    if "," in text:
        head = text.split(",", 1)[0].strip()
        if head:
            return head
    parts = text.split()
    return parts[-1] if parts else text


def _paper_link(paper: Any) -> Optional[str]:
    doi = str(_field(paper, "doi") or "").strip()
    if doi:
        if doi.lower().startswith(("http://", "https://")):
            return doi
        return f"https://doi.org/{doi}"
    url = str(_field(paper, "url") or "").strip()
    return url or None


def _apa_inline_label(paper: Any) -> str:
    authors = _author_list(paper)
    year = str(_field(paper, "year") or "").strip() or "n.d."
    if not authors:
        who = "Anonymous"
    elif len(authors) == 1:
        who = _author_surname(authors[0])
    elif len(authors) == 2:
        who = f"{_author_surname(authors[0])} & {_author_surname(authors[1])}"
    else:
        who = f"{_author_surname(authors[0])} et al."
    return f"{who}, {year}"


def _apa_reference(paper: Any) -> str:
    authors = _author_list(paper)
    if not authors:
        author_part = "Anonymous"
    elif len(authors) == 1:
        author_part = authors[0]
    elif len(authors) == 2:
        author_part = f"{authors[0]}, & {authors[1]}"
    else:
        author_part = ", ".join(authors[:-1]) + f", & {authors[-1]}"
    year = str(_field(paper, "year") or "").strip() or "n.d."
    title = str(_field(paper, "title") or "").strip() or "Untitled"
    if not title.endswith((".", "?", "!")):
        title = f"{title}."
    parts = [f"{author_part} ({year}). {title}"]
    venue = str(_field(paper, "venue") or "").strip()
    if venue:
        parts.append(f"*{venue}*.")
    link = _paper_link(paper)
    if link:
        parts.append(link)
    return " ".join(parts)


def _apa_sort_key(paper: Any) -> Tuple[str, str, str]:
    authors = _author_list(paper)
    title = str(_field(paper, "title") or "").strip()
    who = _author_surname(authors[0]) if authors else title
    return (who.lower(), str(_field(paper, "year") or ""), title.lower())


def _ieee_reference(paper: Any, number: int) -> str:
    authors = _author_list(paper)
    author_part = ", ".join(authors) if authors else "Anonymous"
    title = str(_field(paper, "title") or "").strip() or "Untitled"
    venue = str(_field(paper, "venue") or "").strip()
    year = str(_field(paper, "year") or "").strip()
    tail_parts = [part for part in (venue, year) if part]
    entry = f'[{number}] {author_part}, "{title},"'
    if tail_parts:
        entry += " " + ", ".join(tail_parts) + "."
    else:
        entry += "."
    doi = str(_field(paper, "doi") or "").strip()
    if doi:
        entry += f" doi: {doi}."
    else:
        url = str(_field(paper, "url") or "").strip()
        if url:
            entry += f" {url}."
    return entry


def _gbt_reference(paper: Any, number: int) -> str:
    """GB/T 7714 顺序编码制（简化）：``[n] 作者. 题名[J]. 刊名, 年. 链接.``

    无刊名时用 ``[EB/OL]`` 文献类型标识；作者超过 3 人截断为 ``et al``。
    """
    authors = _author_list(paper)
    if not authors:
        author_part = "Anonymous"
    elif len(authors) > 3:
        author_part = ", ".join(authors[:3]) + ", et al"
    else:
        author_part = ", ".join(authors)
    title = str(_field(paper, "title") or "").strip() or "Untitled"
    venue = str(_field(paper, "venue") or "").strip()
    year = str(_field(paper, "year") or "").strip()
    if venue:
        tail = ", ".join(part for part in (venue, year) if part)
        entry = f"[{number}] {author_part}. {title}[J]. {tail}."
    else:
        entry = f"[{number}] {author_part}. {title}[EB/OL]."
        if year:
            entry += f" {year}."
    link = _paper_link(paper)
    if link:
        entry += f" {link}."
    return entry


def format_draft_with_references(
    draft: str,
    papers: Sequence[Any],
    style: Optional[str] = "apa",
) -> FormattedDraft:
    """把正文中的 ``[cite:key]`` 替换为所选样式引文并生成参考文献列表。

    - 未知 key（不在 ``papers``）保持 ``[cite:key]`` 原样并记录在 ``unknown_keys``。
    - 无任何有效引用时不追加 References 节。
    """
    normalized = normalize_citation_style(style)
    by_key: Dict[str, Any] = {}
    for paper in papers or ():
        key = str(_field(paper, "paper_key") or "").strip()
        if key and key not in by_key:
            by_key[key] = paper

    cited_order: List[str] = []
    unknown: List[str] = []

    def register(key: str) -> None:
        if key in by_key:
            if key not in cited_order:
                cited_order.append(key)
        elif key not in unknown:
            unknown.append(key)

    def replace_run(match: re.Match[str]) -> str:
        keys = CITATION_RE.findall(match.group(0))
        for key in keys:
            register(key)
        if normalized == "apa":
            labels = [_apa_inline_label(by_key[key]) for key in keys if key in by_key]
            parts: List[str] = []
            if labels:
                parts.append("(" + "; ".join(labels) + ")")
            parts.extend(f"[cite:{key}]" for key in keys if key not in by_key)
            return " ".join(parts)
        numbers = [f"[{cited_order.index(key) + 1}]" for key in keys if key in by_key]
        parts = []
        if numbers:
            parts.append(", ".join(numbers))
        parts.extend(f"[cite:{key}]" for key in keys if key not in by_key)
        return " ".join(parts)

    replaced = CITATION_RUN_RE.sub(replace_run, draft or "")

    references: List[str] = []
    if cited_order:
        if normalized == "apa":
            ordered = sorted((by_key[key] for key in cited_order), key=_apa_sort_key)
            references = [_apa_reference(paper) for paper in ordered]
        elif normalized == "gbt7714":
            references = [
                _gbt_reference(by_key[key], index + 1)
                for index, key in enumerate(cited_order)
            ]
        else:
            references = [
                _ieee_reference(by_key[key], index + 1)
                for index, key in enumerate(cited_order)
            ]
        body = replaced.rstrip() + "\n\n" + REFERENCES_HEADING + "\n\n"
        body += "\n\n".join(references) + "\n"
    else:
        body = replaced

    return FormattedDraft(
        text=body,
        references=tuple(references),
        cited_keys=tuple(cited_order),
        unknown_keys=tuple(unknown),
        style=normalized,
    )


@dataclass(frozen=True)
class CitationCheckResult:
    """单环节引用检查结果（只读，不改写稿件文本）。"""

    style: str
    checked: bool
    paper_count: int
    citation_count: int
    cited_keys: Tuple[str, ...]
    unknown_keys: Tuple[str, ...]
    uncited_keys: Tuple[str, ...]
    references: Tuple[str, ...]


def check_draft_citations(
    draft: str,
    papers: Sequence[Any],
    style: Optional[str] = "apa",
) -> CitationCheckResult:
    """检查稿件引用标记：可核验 key / 未知 key / 未引文献 / 参考文献预览。

    - 有文献池：``format_draft_with_references`` 给出可核验被引 key（首次出现序）、
      未知 key 与按样式格式化的参考文献；``uncited_keys`` = 池内未被引 key（池序）。
    - 无文献池：``checked=False``，只统计正文中出现的 ``[cite:*]``（去重首次出现序），
      不做未知/未引判定。
    """
    normalized = normalize_citation_style(style)
    pool: Dict[str, Any] = {}
    for paper in papers or ():
        key = str(_field(paper, "paper_key") or "").strip()
        if key and key not in pool:
            pool[key] = paper

    occurrences = CITATION_RE.findall(draft or "")
    if not pool:
        seen: List[str] = []
        for key in occurrences:
            if key not in seen:
                seen.append(key)
        return CitationCheckResult(
            style=normalized,
            checked=False,
            paper_count=0,
            citation_count=len(occurrences),
            cited_keys=tuple(seen),
            unknown_keys=(),
            uncited_keys=(),
            references=(),
        )

    formatted = format_draft_with_references(draft or "", pool.values(), normalized)
    uncited = tuple(key for key in pool if key not in formatted.cited_keys)
    return CitationCheckResult(
        style=formatted.style,
        checked=True,
        paper_count=len(pool),
        citation_count=len(occurrences),
        cited_keys=formatted.cited_keys,
        unknown_keys=formatted.unknown_keys,
        uncited_keys=uncited,
        references=formatted.references,
    )


__all__ = [
    "CITATION_RE",
    "CITATION_RUN_RE",
    "CitationCheckResult",
    "FormattedDraft",
    "REFERENCES_HEADING",
    "SUPPORTED_STYLES",
    "check_draft_citations",
    "format_draft_with_references",
    "normalize_citation_style",
]
