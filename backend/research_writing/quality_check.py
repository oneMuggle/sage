"""写作质量纪律：纯函数确定性检查（不调 LLM）。

把 academic-paper ``writing_quality_check.md`` 的措辞诊断思想落到确定性规则：
铺垫开场（throat_clearing）、空泛/夸大词（vague_term）、元话语（meta_commentary）、
以及引用支撑纪律（uncited_strong_claim，仅引用章节启用）。

**全部 advisory、永不阻塞**：不做词汇配额、不做 pass/fail 分数，只把可疑之处
连同句子摘录与修改建议暴露给作者判断。``clean`` 仅表示"本轮无提示"。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Tuple``），
不得改为 PEP 585/604（win7 分支同模块共用）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

from backend.research_writing.anti_leakage import extract_material_gaps
from backend.research_writing.section_writer import CITATION_RE, count_words

#: 所有问题均为建议级，不参与任何门禁判定。
ADVISORY = "advisory"

KIND_THROAT_CLEARING = "throat_clearing"
KIND_VAGUE_TERM = "vague_term"
KIND_META_COMMENTARY = "meta_commentary"
KIND_UNCITED_STRONG_CLAIM = "uncited_strong_claim"
KIND_MATERIAL_GAP = "material_gap"
KIND_OVERCLAIM = "overclaim"
KIND_EM_DASH = "em_dash"
KIND_CONSISTENCY = "consistency"

#: em dash（—）超过该次数提示（Nature 系期刊默认避免破折号）。
EM_DASH_THRESHOLD = 3

#: overclaim（超声称）词表（英文按词边界；中文子串）。
_OVERCLAIM_TERMS: Tuple[Tuple[str, str], ...] = (
    ("proves", "改用 suggests / indicates（除非确有形式证明）"),
    ("proved", "改用 suggested / indicated"),
    ("proven", "改用 shown / demonstrated"),
    ("conclusively", "删去或给出证据边界"),
    ("unprecedented", "说明与既有工作的具体差异"),
    ("superior", "给出对比基线与幅度"),
    ("revolutionary", "改用 novel / improved"),
    ("irrefutable", "改用 supporting evidence"),
)
_OVERCLAIM_TERMS_ZH: Tuple[Tuple[str, str], ...] = (
    ("无可辩驳", "改用有证据支持"),
    ("前所未有", "说明与既有工作的具体差异"),
    ("史无前例", "说明与既有工作的具体差异"),
    ("彻底证明", "改用结果表明 / 支持"),
    ("完全颠覆", "说明对比基线与幅度"),
)

#: 铺垫开场（英文大小写不敏感；中文直接子串匹配）。
_THROAT_CLEARING_PHRASES: Tuple[str, ...] = (
    "it is important to note that",
    "it's important to note that",
    "it should be noted that",
    "it is worth mentioning that",
    "in the realm of",
    "when it comes to",
    "at the end of the day",
    "with that being said",
    "it goes without saying",
    "as a matter of fact",
    "in today's rapidly evolving",
    "值得注意的是",
    "需要指出的是",
    "众所周知",
    "毋庸置疑",
    "不言而喻",
)

#: 空泛/夸大词 → 建议替代（英文按词边界、大小写不敏感计数）。
_VAGUE_TERMS: Tuple[Tuple[str, str], ...] = (
    ("delve", "改用 examine / investigate / analyze"),
    ("tapestry", "改用 network / interplay / system"),
    ("pivotal", "改用 important / central / key"),
    ("crucial", "改用 essential / necessary / critical"),
    ("foster", "改用 promote / develop / cultivate"),
    ("showcase", "改用 demonstrate / illustrate / present"),
    ("testament", "改用 evidence / indicator"),
    ("leverage", "改用 use / employ / apply"),
    ("embark", "改用 begin / initiate / undertake"),
    ("underscore", "改用 emphasize / highlight / stress"),
    ("multifaceted", "改用 complex / varied / diverse"),
    ("nuanced", "改用 subtle / detailed / qualified"),
    ("comprehensive", "改用 thorough / extensive / detailed"),
    ("robust", "改用 reliable / strong / rigorous"),
    ("intricate", "改用 complex / detailed / elaborate"),
    ("cornerstone", "改用 foundation / basis / core element"),
    ("paradigm", "改用 framework / model / approach（paradigm shift 豁免）"),
    ("synergy", "改用 interaction / cooperation / combined effect"),
    ("holistic", "改用 integrated / whole-system（需先定义）"),
    ("streamline", "改用 simplify / optimize"),
    ("cutting-edge", "改用 recent / advanced / state-of-the-art"),
    ("groundbreaking", "改用 novel / innovative / original"),
    ("realm", "改用 domain / field / area"),
    ("compelling", "改用 persuasive / clear"),
    ("meticulous", "改用 careful / detailed"),
    ("seamless", "改用 smooth / integrated"),
    ("navigate", "改用 manage / address / handle"),
    ("landscape", "改用 field / area"),
    ("illuminate", "改用 clarify / explain"),
    ("unveil", "改用 introduce / present"),
    ("transformative", "改用 substantial / significant"),
    ("innovative", "改用 new / improved（说明新在哪里）"),
)

#: 中文空泛词（子串计数）。
_VAGUE_TERMS_ZH: Tuple[Tuple[str, str], ...] = (
    ("深入探讨", "改用分析 / 考察 / 研究"),
    ("全面提升", "给出具体提升维度与幅度"),
    ("极大地", "给出具体幅度或删去"),
    ("至关重要", "改用重要 / 关键（或给出依据）"),
)

#: 元话语（"本节将讨论…"式句子）。
_META_COMMENTARY_PATTERNS: Tuple[re.Pattern, ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"本节将\s*(讨论|介绍|阐述|分析|聚焦)",
        r"this section\s+(will\s+(discuss|examine|introduce|analyze)"
        r"|discusses|examines)",
        r"this paper\s+will\s+discuss",
        r"we\s+now\s+turn\s+to",
    )
)

#: 强断言标记（英文按词边界；中文子串）。仅引用章节、且句内无 [cite:] 时提示。
_STRONG_CLAIM_EN: Tuple[str, ...] = (
    "all",
    "always",
    "never",
    "undoubtedly",
    "clearly shows",
    "clearly demonstrates",
    "proves that",
)
_STRONG_CLAIM_ZH: Tuple[str, ...] = (
    "所有",
    "总是",
    "从未",
    "毫无疑问",
    "显然",
    "证明了",
    "充分证明",
    "必然",
)

_STRONG_CLAIM_EN_RE: Tuple[re.Pattern, ...] = tuple(
    re.compile(r"\b" + re.escape(word) + r"\b", re.IGNORECASE)
    for word in _STRONG_CLAIM_EN
)

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?])\s*|(?<=\.)\s+")
_PARAGRAPH_SPLIT_RE = re.compile(r"\n\s*\n")


@dataclass(frozen=True)
class WritingQualityIssue:
    """单条写作质量提示（advisory）。"""

    kind: str
    severity: str
    paragraph: int
    snippet: str
    suggestion: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "severity": self.severity,
            "paragraph": self.paragraph,
            "snippet": self.snippet,
            "suggestion": self.suggestion,
        }


@dataclass(frozen=True)
class WritingQualityReport:
    """整节写作质量报告（纯函数派生，不落库）。"""

    issues: Tuple[WritingQualityIssue, ...]
    counts: Dict[str, int]
    citation_count: int
    word_count: int
    clean: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "issues": [issue.to_dict() for issue in self.issues],
            "counts": dict(self.counts),
            "citation_count": self.citation_count,
            "word_count": self.word_count,
            "clean": self.clean,
        }


def _split_paragraphs(text: str) -> List[str]:
    return [
        part.strip() for part in _PARAGRAPH_SPLIT_RE.split(text or "") if part.strip()
    ]


def _split_sentences(paragraph: str) -> List[str]:
    return [
        part.strip()
        for part in _SENTENCE_SPLIT_RE.split(paragraph)
        if part and part.strip()
    ]


def _snippet(sentence: str, limit: int = 80) -> str:
    return sentence.strip()[:limit]


def _paragraph_index_for(paragraphs: List[str], needle: str) -> int:
    """返回 needle 首次出现的段落序号（大小写不敏感；找不到时返回 0）。"""
    lowered = needle.lower()
    for index, paragraph in enumerate(paragraphs):
        if lowered in paragraph.lower():
            return index
    return 0


def _vague_term_occurrences(text: str, term: str) -> int:
    if term.isascii():
        pattern = re.compile(r"\b" + re.escape(term) + r"\b", re.IGNORECASE)
        if term == "paradigm":
            pattern = re.compile(r"\bparadigm\b(?!\s+shift)", re.IGNORECASE)
        return len(pattern.findall(text))
    return text.count(term)


_NUM_TOKEN_RE = re.compile(r"(?<![\w.,])(\d+(?:\.\d+)?)(%?)(?![\d.,])")
_HYPHEN_TERM_RE = re.compile(r"\b[A-Za-z]+(?:-[A-Za-z]+)+\b")


def _consistency_issues(
    content: str, paragraphs: List[str]
) -> List[WritingQualityIssue]:
    """确定性一致性扫描：同一数值多写法、连字符/空格术语变体。"""
    issues: List[WritingQualityIssue] = []
    # 按 (数值, 百分号) 分桶——「10」与「10%」不是同一数值，避免误报
    variants_by_value: Dict[Tuple[float, str], set] = {}
    for match in _NUM_TOKEN_RE.finditer(content or ""):
        raw = match.group(0)
        try:
            value = float(match.group(1))
        except ValueError:
            continue
        variants_by_value.setdefault((value, match.group(2)), set()).add(raw)
    for (value, percent), variants in sorted(variants_by_value.items()):
        if len(variants) <= 1:
            continue
        sample = "、".join(sorted(variants))
        unit = "（百分数）" if percent else ""
        issues.append(
            WritingQualityIssue(
                kind=KIND_CONSISTENCY,
                severity=ADVISORY,
                paragraph=_paragraph_index_for(paragraphs, sorted(variants)[0]),
                snippet=f"数值 {value:g}{unit} 存在多种写法：{sample}",
                suggestion="同一数值统一写法 / 精度 / 百分号",
            )
        )
    lowered = (content or "").lower()
    hyphen_terms = sorted(
        {match.group(0).lower() for match in _HYPHEN_TERM_RE.finditer(content or "")}
    )
    for term in hyphen_terms:
        spaced = term.replace("-", " ")
        if spaced != term and spaced in lowered:
            issues.append(
                WritingQualityIssue(
                    kind=KIND_CONSISTENCY,
                    severity=ADVISORY,
                    paragraph=_paragraph_index_for(paragraphs, term),
                    snippet=f"「{term}」与「{spaced}」混用",
                    suggestion="同一术语统一连字符写法",
                )
            )
    return issues


def check_writing_quality(
    text: str,
    requires_citations: bool = False,
    max_issues_per_kind: int = 10,
) -> WritingQualityReport:
    """确定性扫描一节正文，返回 advisory 级写作质量报告。"""
    content = text or ""
    paragraphs = _split_paragraphs(content)
    cap = max(0, int(max_issues_per_kind))

    sentence_issues: List[WritingQualityIssue] = []
    for paragraph_index, paragraph in enumerate(paragraphs):
        for sentence in _split_sentences(paragraph):
            lowered = sentence.lower()
            if any(phrase in lowered for phrase in _THROAT_CLEARING_PHRASES):
                sentence_issues.append(
                    WritingQualityIssue(
                        kind=KIND_THROAT_CLEARING,
                        severity=ADVISORY,
                        paragraph=paragraph_index,
                        snippet=_snippet(sentence),
                        suggestion="删除铺垫语，直接陈述内容",
                    )
                )
            if any(pattern.search(sentence) for pattern in _META_COMMENTARY_PATTERNS):
                sentence_issues.append(
                    WritingQualityIssue(
                        kind=KIND_META_COMMENTARY,
                        severity=ADVISORY,
                        paragraph=paragraph_index,
                        snippet=_snippet(sentence),
                        suggestion="直接展开内容，删除元话语（如“本节将讨论…”）",
                    )
                )
            if requires_citations and "[cite:" not in sentence:
                strong = any(
                    pattern.search(sentence) for pattern in _STRONG_CLAIM_EN_RE
                ) or any(marker in sentence for marker in _STRONG_CLAIM_ZH)
                if strong:
                    sentence_issues.append(
                        WritingQualityIssue(
                            kind=KIND_UNCITED_STRONG_CLAIM,
                            severity=ADVISORY,
                            paragraph=paragraph_index,
                            snippet=_snippet(sentence),
                            suggestion=(
                                "强断言但未附引用：补充 [cite:key] 证据，"
                                "或改用谨慎措辞（suggest / indicate）"
                            ),
                        )
                    )
        # 材料缺口在段落层扫描：占位说明内可含句末标点，按句切分会切碎标记。
        for gap in extract_material_gaps(paragraph, max_gaps=cap):
            sentence_issues.append(
                WritingQualityIssue(
                    kind=KIND_MATERIAL_GAP,
                    severity=ADVISORY,
                    paragraph=paragraph_index,
                    snippet=_snippet(gap.snippet),
                    suggestion="材料缺口占位符：补充对应材料后替换为正文（或删除该要点）",
                )
            )

    vague_issues: List[WritingQualityIssue] = []
    for term, suggestion in _VAGUE_TERMS:
        count = _vague_term_occurrences(content, term)
        if count <= 0:
            continue
        vague_issues.append(
            WritingQualityIssue(
                kind=KIND_VAGUE_TERM,
                severity=ADVISORY,
                paragraph=_paragraph_index_for(paragraphs, term),
                snippet=f"「{term}」出现 {count} 次",
                suggestion=suggestion,
            )
        )
    for term, suggestion in _VAGUE_TERMS_ZH:
        count = content.count(term)
        if count <= 0:
            continue
        vague_issues.append(
            WritingQualityIssue(
                kind=KIND_VAGUE_TERM,
                severity=ADVISORY,
                paragraph=_paragraph_index_for(paragraphs, term),
                snippet=f"「{term}」出现 {count} 次",
                suggestion=suggestion,
            )
        )

    extra_issues: List[WritingQualityIssue] = []
    for term, suggestion in _OVERCLAIM_TERMS + _OVERCLAIM_TERMS_ZH:
        count = (
            _vague_term_occurrences(content, term)
            if term.isascii()
            else content.count(term)
        )
        if count <= 0:
            continue
        extra_issues.append(
            WritingQualityIssue(
                kind=KIND_OVERCLAIM,
                severity=ADVISORY,
                paragraph=_paragraph_index_for(paragraphs, term),
                snippet=f"「{term}」出现 {count} 次",
                suggestion=suggestion,
            )
        )
    em_dash_count = content.count("—")
    if em_dash_count > EM_DASH_THRESHOLD:
        extra_issues.append(
            WritingQualityIssue(
                kind=KIND_EM_DASH,
                severity=ADVISORY,
                paragraph=_paragraph_index_for(paragraphs, "—"),
                snippet=f"「—」出现 {em_dash_count} 次（阈值 {EM_DASH_THRESHOLD}）",
                suggestion="改用分号、括号或逗号；Nature 系期刊默认避免破折号",
            )
        )
    extra_issues.extend(_consistency_issues(content, paragraphs))

    issues = _cap_per_kind(sentence_issues + vague_issues + extra_issues, cap)
    counts: Dict[str, int] = {}
    for issue in issues:
        counts[issue.kind] = counts.get(issue.kind, 0) + 1

    return WritingQualityReport(
        issues=issues,
        counts=counts,
        citation_count=len(CITATION_RE.findall(content)),
        word_count=count_words(content),
        clean=not issues,
    )


def _cap_per_kind(
    issues: List[WritingQualityIssue], cap: int
) -> Tuple[WritingQualityIssue, ...]:
    """按 kind 保留前 ``cap`` 条，保持原始顺序。"""
    seen: Dict[str, int] = {}
    kept: List[WritingQualityIssue] = []
    for issue in issues:
        used = seen.get(issue.kind, 0)
        if used >= cap:
            continue
        seen[issue.kind] = used + 1
        kept.append(issue)
    return tuple(kept)


__all__ = [
    "ADVISORY",
    "EM_DASH_THRESHOLD",
    "KIND_CONSISTENCY",
    "KIND_EM_DASH",
    "KIND_MATERIAL_GAP",
    "KIND_META_COMMENTARY",
    "KIND_OVERCLAIM",
    "KIND_THROAT_CLEARING",
    "KIND_UNCITED_STRONG_CLAIM",
    "KIND_VAGUE_TERM",
    "WritingQualityIssue",
    "WritingQualityReport",
    "check_writing_quality",
]
