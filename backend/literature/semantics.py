"""claim 语义支撑的确定性分级（Layer 3c）。

LLM 负责判断"相关不相关"，本模块负责确定性判定"方向是否相反"与"定位是否充分"，
使 rubric 能够对语义问题真正扣分，而不是只统计 verdict 计数。

三级支撑级别：

* ``supported``    引文片段明确支撑 claim 表述
* ``weak``         引文相关但支撑不完整（缺限定条件 / 范围不符 / 无法定位）
* ``contradicted`` 引文与 claim 表述方向相反
"""

from __future__ import annotations

import re
from typing import Dict, Set

SUPPORT_LEVELS: Dict[str, int] = {
    "supported": 0,
    "weak": 1,
    "contradicted": 2,
}

#: 语义问题分类取值。
SEMANTIC_CLASSES = (
    "none",
    "partial_scope",
    "direction_mismatch",
    "no_support",
    "evidence_missing",
    "unlocatable",
)

#: 保守的否定词表：只收录基本不构成歧义的强否定表述，
#: 避免中文"不同/不断"这类常用词造成方向误判。
_NEGATION_MARKERS = (
    "不显著",
    "无显著",
    "没有显著",
    "不相关",
    "不支持",
    "并不",
    "并非",
    "不是",
    "未见",
    "未能",
    "not ",
    "no ",
    "never",
    "without",
    "failed to",
)

_CERTAINTY_MARKERS = ("一定", "必然", "总是", "所有", "全部", "always", "all ")

_CJK_RE = re.compile(r"[一-鿿]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{3,}")
_LATIN_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "this",
        "with",
        "from",
        "was",
        "were",
        "has",
        "have",
        "had",
        "are",
        "but",
        "not",
        "its",
        "their",
        "there",
        "these",
        "those",
        "which",
        "than",
        "then",
    }
)

_VERDICT_TO_LEVEL: Dict[str, str] = {
    "supported": "supported",
    "flagged": "weak",
    "unclear": "weak",
    "unsupported": "contradicted",
    "unresolved": "weak",
    "unverified": "weak",
}

_VERDICT_TO_SEMANTIC: Dict[str, str] = {
    "supported": "none",
    "flagged": "partial_scope",
    "unclear": "partial_scope",
    "unsupported": "no_support",
    "unresolved": "evidence_missing",
    "unverified": "evidence_missing",
}


def level_for_verdict(verdict: str) -> str:
    """把 claim verdict 映射到三级支撑级别。未知 verdict 按 weak 处理。"""
    return _VERDICT_TO_LEVEL.get(str(verdict or "").strip().lower(), "weak")


def semantic_class_for_verdict(verdict: str) -> str:
    """把 claim verdict 映射到默认语义分类（locator 校验可再细化）。"""
    return _VERDICT_TO_SEMANTIC.get(str(verdict or "").strip().lower(), "partial_scope")


def _has_negation(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _NEGATION_MARKERS)


def _has_certainty(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _CERTAINTY_MARKERS)


def content_tokens(text: str) -> Set[str]:
    """抽取用于重叠比对的"内容词"：中文二元组 + 西文单词。

    中文没有空格分词，这里用字符二元组近似，既能容忍停用词差异，
    又能把"不同方法"这类共现误判挡掉一部分。
    """
    tokens: Set[str] = set()
    cjk = _CJK_RE.findall(text or "")
    for index in range(len(cjk) - 1):
        tokens.add(cjk[index] + cjk[index + 1])
    for word in _LATIN_WORD_RE.findall((text or "").lower()):
        if word not in _LATIN_STOPWORDS:
            tokens.add(word)
    return tokens


def has_content_overlap(claim_text: str, quote_text: str) -> bool:
    """claim 与引文是否共享至少一个内容词。"""
    claim_tokens = content_tokens(claim_text)
    if not claim_tokens:
        return False
    return bool(claim_tokens & content_tokens(quote_text))


def classify_semantic_class(claim_text: str, quote_text: str) -> str:
    """判定 claim 与引文片段的语义关系类别。

    返回 ``none`` / ``partial_scope`` / ``direction_mismatch``。

    判定顺序刻意保守：先确认两者讲的是同一件事（有内容词重叠），
    再比较极性，最后才比较限定强度。任何一步不确定都退化为
    ``partial_scope``，避免误判成方向相反。
    """
    claim = str(claim_text or "")
    quote = str(quote_text or "")
    if not claim.strip() or not quote.strip():
        return "partial_scope"
    if not has_content_overlap(claim, quote):
        return "partial_scope"
    if _has_negation(quote) != _has_negation(claim):
        return "direction_mismatch"
    if _has_certainty(claim) and not _has_certainty(quote):
        return "partial_scope"
    return "none"


__all__ = [
    "SEMANTIC_CLASSES",
    "SUPPORT_LEVELS",
    "classify_semantic_class",
    "content_tokens",
    "has_content_overlap",
    "level_for_verdict",
    "semantic_class_for_verdict",
]
