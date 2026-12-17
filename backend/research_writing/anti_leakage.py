"""anti-leakage 材料隔离：写作侧确定性扫描 ``[MATERIAL GAP]`` 占位标记。

对标 ARS ``academic-paper/references/anti_leakage_protocol.md``：写作时优先
会话材料（brief / 文献卡片 / 证据片段 / claims）而非模型参数化记忆；材料未覆盖
的大纲要点写 ``[MATERIAL GAP: 缺口说明]`` 占位（也接受无说明的 ``[MATERIAL GAP]``），
供作者补材料后替换。本模块只做确定性提取，不调 LLM、不改写正文。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Tuple``）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

#: 材料缺口占位标记：``[MATERIAL GAP]`` 或 ``[MATERIAL GAP: 说明]``
#: （大小写不敏感，冒号兼容全角）。
MATERIAL_GAP_RE = re.compile(
    r"\[MATERIAL\s+GAP(?:\s*[:：]\s*([^\]\n]*))?\]", re.IGNORECASE
)

MATERIAL_GAP_MARKER = "[MATERIAL GAP]"
MAX_MATERIAL_GAPS = 20

_SENTENCE_BOUNDARY_RE = re.compile(r"(?<=[。！？!?])\s*|(?<=\.)\s+")
_PARAGRAPH_SPLIT_RE = re.compile(r"\n\s*\n")


@dataclass(frozen=True)
class MaterialGap:
    """单处材料缺口标记（读时派生，不落库）。"""

    note: str
    snippet: str
    paragraph: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "note": self.note,
            "snippet": self.snippet,
            "paragraph": self.paragraph,
        }


def _split_paragraphs(text: str) -> List[str]:
    return [
        part.strip()
        for part in _PARAGRAPH_SPLIT_RE.split(text or "")
        if part.strip()
    ]


def _sentence_spans(paragraph: str) -> List[Tuple[int, int]]:
    """与质量检查同语义的切句偏移区间（供定位标记所在句子摘录）。"""
    spans: List[Tuple[int, int]] = []
    start = 0
    for match in _SENTENCE_BOUNDARY_RE.finditer(paragraph):
        end = match.start()
        if end > start and paragraph[start:end].strip():
            spans.append((start, end))
        start = match.end()
    if start < len(paragraph) and paragraph[start:].strip():
        spans.append((start, len(paragraph)))
    return spans


def _snippet_for_match(
    paragraph: str,
    spans: List[Tuple[int, int]],
    match_start: int,
    match_end: int,
) -> str:
    """取与标记区间重叠的句子片段（标记跨句切分点时拼合多段）。"""
    first = None
    last = None
    for span_start, span_end in spans:
        if span_start < match_end and span_end > match_start:
            if first is None:
                first = span_start
            last = span_end
    if first is None or last is None:
        return paragraph[:120]
    return paragraph[first:last].strip()[:120]


def extract_material_gaps(
    text: str, max_gaps: int = MAX_MATERIAL_GAPS
) -> Tuple[MaterialGap, ...]:
    """提取正文中的 ``[MATERIAL GAP]`` 占位（按出现顺序，最多 ``max_gaps`` 条）。

    直接在段落文本上匹配，标记说明内可含句末标点（如
    ``[MATERIAL GAP: 缺 2020。2023 数据]``）；摘录取标记所在句子片段。
    """
    cap = max(0, int(max_gaps))
    if cap == 0:
        return ()
    gaps: List[MaterialGap] = []
    for paragraph_index, paragraph in enumerate(_split_paragraphs(text)):
        spans = _sentence_spans(paragraph)
        for match in MATERIAL_GAP_RE.finditer(paragraph):
            note = (match.group(1) or "").strip()
            gaps.append(
                MaterialGap(
                    note=note,
                    snippet=_snippet_for_match(
                        paragraph, spans, match.start(), match.end()
                    ),
                    paragraph=paragraph_index,
                )
            )
            if len(gaps) >= cap:
                return tuple(gaps)
    return tuple(gaps)


def has_material_gap(text: str) -> bool:
    """正文是否含至少一处 ``[MATERIAL GAP]`` 占位。"""
    return bool(MATERIAL_GAP_RE.search(text or ""))


__all__ = [
    "MATERIAL_GAP_MARKER",
    "MATERIAL_GAP_RE",
    "MAX_MATERIAL_GAPS",
    "MaterialGap",
    "extract_material_gaps",
    "has_material_gap",
]
