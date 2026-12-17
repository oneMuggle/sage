"""风格校准：从用户历史稿件样本确定性提取写作风格画像（不调 LLM）。

对标 ARS ``shared/style_calibration_protocol.md``：风格画像是软性指引，
优先级 学科规范（硬性）> 目标期刊惯例（强）> 个人风格（软性）。
仅做确定性文本统计（句长 / 段长 / 衔接词 / 谨慎措辞 / 引述动词），
把画像摘要注入分节写作提示词，不改写正文、不参与任何门禁。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Tuple``）。
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.research_writing.models import count_words

#: 单次风格校准最多接受的样本数。
MAX_SAMPLES = 5
#: 建议样本数（少于该值仅作提示，不报错）。
RECOMMENDED_SAMPLES = 3
#: 每类词表只保留出现次数前 N 的偏好词。
TOP_TERMS = 3

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?])\s*|(?<=\.)\s+")
_PARAGRAPH_SPLIT_RE = re.compile(r"\n\s*\n")

#: (展示词, 匹配模式) —— ASCII 模式按词边界忽略大小写，中文模式按子串。
_HEDGING_TERMS: Tuple[Tuple[str, str], ...] = (
    ("suggest", r"suggest(?:s|ed|ing)?"),
    ("indicate", r"indicat(?:e|es|ed|ing)?"),
    ("appear", r"appear(?:s|ed)?"),
    ("may", r"may"),
    ("might", r"might"),
    ("likely", r"likely"),
    ("可能", "可能"),
    ("似乎", "似乎"),
    ("或许", "或许"),
    ("倾向于", "倾向于"),
)

_TRANSITION_TERMS: Tuple[Tuple[str, str], ...] = (
    ("however", r"however"),
    ("therefore", r"therefore"),
    ("thus", r"thus"),
    ("moreover", r"moreover"),
    ("furthermore", r"furthermore"),
    ("consequently", r"consequently"),
    ("nevertheless", r"nevertheless"),
    ("meanwhile", r"meanwhile"),
    ("in contrast", r"in\s+contrast"),
    ("on the other hand", r"on\s+the\s+other\s+hand"),
    ("然而", "然而"),
    ("因此", "因此"),
    ("此外", "此外"),
    ("与此同时", "与此同时"),
    ("相反", "相反"),
    ("综上", "综上"),
    ("另一方面", "另一方面"),
    ("首先", "首先"),
    ("其次", "其次"),
)

_REPORTING_VERBS: Tuple[Tuple[str, str], ...] = (
    ("found", r"found"),
    ("showed", r"showed|shows"),
    ("demonstrated", r"demonstrated|demonstrates|demonstrate"),
    ("argued", r"argued|argues|argue"),
    ("noted", r"noted|notes"),
    ("reported", r"reported|reports"),
    ("proposed", r"proposed|proposes"),
    ("observed", r"observed|observes"),
    ("suggested", r"suggested|suggests"),
    ("indicated", r"indicated|indicates"),
    ("发现", "发现"),
    ("表明", "表明"),
    ("提出", "提出"),
    ("指出", "指出"),
    ("认为", "认为"),
    ("证实", "证实"),
    ("观察到", "观察到"),
)


def _compile_terms(
    table: Tuple[Tuple[str, str], ...],
) -> Tuple[Tuple[str, Optional[re.Pattern]], ...]:
    compiled: List[Tuple[str, Optional[re.Pattern]]] = []
    for term, pattern in table:
        if pattern.isascii():
            compiled.append(
                (term, re.compile(r"\b" + pattern + r"\b", re.IGNORECASE))
            )
        else:
            compiled.append((term, None))
    return tuple(compiled)


_COMPILED_HEDGING = _compile_terms(_HEDGING_TERMS)
_COMPILED_TRANSITIONS = _compile_terms(_TRANSITION_TERMS)
_COMPILED_REPORTING = _compile_terms(_REPORTING_VERBS)


@dataclass(frozen=True)
class TermCount:
    """单个偏好词及其出现次数。"""

    term: str
    count: int

    def to_dict(self) -> Dict[str, Any]:
        return {"term": self.term, "count": self.count}


@dataclass(frozen=True)
class StyleProfile:
    """用户写作风格画像（确定性统计，读时注入提示词）。"""

    sample_count: int
    sentence_count: int
    paragraph_count: int
    avg_sentence_words: float
    sentence_length_std: float
    avg_sentences_per_paragraph: float
    hedging_terms: Tuple[TermCount, ...] = ()
    transition_terms: Tuple[TermCount, ...] = ()
    reporting_verbs: Tuple[TermCount, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sample_count": self.sample_count,
            "sentence_count": self.sentence_count,
            "paragraph_count": self.paragraph_count,
            "avg_sentence_words": self.avg_sentence_words,
            "sentence_length_std": self.sentence_length_std,
            "avg_sentences_per_paragraph": self.avg_sentences_per_paragraph,
            "hedging_terms": [item.to_dict() for item in self.hedging_terms],
            "transition_terms": [item.to_dict() for item in self.transition_terms],
            "reporting_verbs": [item.to_dict() for item in self.reporting_verbs],
        }

    @classmethod
    def from_dict(cls, raw: Any) -> Optional[StyleProfile]:
        """从存储的 JSON 还原画像；形状非法时返回 None（读侧 fail-open）。"""
        if not isinstance(raw, dict):
            return None
        required = (
            "sample_count",
            "sentence_count",
            "paragraph_count",
            "avg_sentence_words",
            "sentence_length_std",
            "avg_sentences_per_paragraph",
        )
        if any(raw.get(key) is None for key in required):
            return None

        def _parse_terms(items: Any) -> Optional[Tuple[TermCount, ...]]:
            if items is None:
                return ()
            if not isinstance(items, (list, tuple)):  # noqa: UP038 — py38 兼容
                return None
            parsed: List[TermCount] = []
            for item in items:
                if not isinstance(item, dict):
                    return None
                term = str(item.get("term") or "").strip()
                count = item.get("count")
                if not term or not isinstance(count, int) or isinstance(count, bool):
                    return None
                parsed.append(TermCount(term=term, count=count))
            return tuple(parsed)

        hedging = _parse_terms(raw.get("hedging_terms"))
        transitions = _parse_terms(raw.get("transition_terms"))
        reporting = _parse_terms(raw.get("reporting_verbs"))
        if hedging is None or transitions is None or reporting is None:
            return None
        try:
            return cls(
                sample_count=int(raw.get("sample_count") or 0),
                sentence_count=int(raw.get("sentence_count") or 0),
                paragraph_count=int(raw.get("paragraph_count") or 0),
                avg_sentence_words=float(raw.get("avg_sentence_words") or 0.0),
                sentence_length_std=float(raw.get("sentence_length_std") or 0.0),
                avg_sentences_per_paragraph=float(
                    raw.get("avg_sentences_per_paragraph") or 0.0
                ),
                hedging_terms=hedging,
                transition_terms=transitions,
                reporting_verbs=reporting,
            )
        except (TypeError, ValueError):
            return None


def _split_paragraphs(text: str) -> List[str]:
    return [
        part.strip()
        for part in _PARAGRAPH_SPLIT_RE.split(text or "")
        if part.strip()
    ]


def _split_sentences(paragraph: str) -> List[str]:
    return [
        part.strip()
        for part in _SENTENCE_SPLIT_RE.split(paragraph)
        if part and part.strip()
    ]


def _count_term(text: str, term: str, pattern: Optional[re.Pattern]) -> int:
    if pattern is None:
        return text.count(term)
    return len(pattern.findall(text))


def _top_terms(
    text: str, compiled: Tuple[Tuple[str, Optional[re.Pattern]], ...]
) -> Tuple[TermCount, ...]:
    counts: List[TermCount] = []
    for term, pattern in compiled:
        count = _count_term(text, term, pattern)
        if count > 0:
            counts.append(TermCount(term=term, count=count))
    counts.sort(key=lambda item: (-item.count, item.term))
    return tuple(counts[:TOP_TERMS])


def build_style_profile(samples: Sequence[str]) -> StyleProfile:
    """从用户历史稿件样本提取确定性的风格画像（不调 LLM）。"""
    cleaned = [
        str(sample).strip()
        for sample in (samples or ())
        if isinstance(sample, str) and sample.strip()
    ]
    if not cleaned:
        raise ValueError("至少需要一篇非空的写作样本")
    if len(cleaned) > MAX_SAMPLES:
        raise ValueError(f"样本数量过多：最多支持 {MAX_SAMPLES} 篇")

    paragraph_count = 0
    sentence_lengths: List[int] = []
    sentences_per_paragraph: List[int] = []
    for sample in cleaned:
        for paragraph in _split_paragraphs(sample):
            sentences = _split_sentences(paragraph)
            if not sentences:
                continue
            paragraph_count += 1
            sentences_per_paragraph.append(len(sentences))
            sentence_lengths.extend(count_words(sentence) for sentence in sentences)
    if not sentence_lengths:
        raise ValueError("写作样本中没有可统计的句子")

    combined = "\n\n".join(cleaned)
    return StyleProfile(
        sample_count=len(cleaned),
        sentence_count=len(sentence_lengths),
        paragraph_count=paragraph_count,
        avg_sentence_words=round(statistics.mean(sentence_lengths), 1),
        sentence_length_std=round(statistics.pstdev(sentence_lengths), 1),
        avg_sentences_per_paragraph=round(
            statistics.mean(sentences_per_paragraph), 1
        ),
        hedging_terms=_top_terms(combined, _COMPILED_HEDGING),
        transition_terms=_top_terms(combined, _COMPILED_TRANSITIONS),
        reporting_verbs=_top_terms(combined, _COMPILED_REPORTING),
    )


def format_style_guidance(profile: Any) -> str:
    """把风格画像渲染为提示词块（接受 StyleProfile 或已序列化 dict）。"""
    if isinstance(profile, StyleProfile):
        data: Dict[str, Any] = profile.to_dict()
    elif isinstance(profile, dict):
        data = profile
    else:
        return ""

    def _terms_text(items: Any) -> str:
        rows = [
            item
            for item in (items or ())
            if isinstance(item, dict) and item.get("term")
        ]
        if not rows:
            return "（未检出显著偏好）"
        return "、".join(
            "{}({})".format(item["term"], item.get("count", 0)) for item in rows
        )

    return "\n".join(
        [
            "优先级：学科规范（硬性）> 目标期刊惯例（强）> 个人风格（软性）；冲突时以规范为准。",
            "样本数量：{} 篇".format(data.get("sample_count", 0)),
            "句长：平均 {} 词（标准差 {}）".format(
                data.get("avg_sentence_words", 0),
                data.get("sentence_length_std", 0),
            ),
            "段落：平均每段 {} 句".format(data.get("avg_sentences_per_paragraph", 0)),
            "谨慎措辞偏好：{}".format(_terms_text(data.get("hedging_terms"))),
            "衔接词偏好：{}".format(_terms_text(data.get("transition_terms"))),
            "引述动词偏好：{}".format(_terms_text(data.get("reporting_verbs"))),
        ]
    )


__all__ = [
    "MAX_SAMPLES",
    "RECOMMENDED_SAMPLES",
    "StyleProfile",
    "TermCount",
    "build_style_profile",
    "format_style_guidance",
]
