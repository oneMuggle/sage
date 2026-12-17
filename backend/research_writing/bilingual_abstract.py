"""双语摘要：从稿件草稿独立撰写中英文摘要 + 关键词（LLM 严格 JSON）。

对标 ARS ``academic-paper/agents/abstract_bilingual_agent.md``：
- 两版摘要各自目标语言从零撰写，不是逐字翻译；结构对齐（背景 / 目的 / 方法 / 发现 / 意义）
- 摘要不使用引用标记；中文 200-300 字，英文 150-250 词；每版关键词 3-6 个
- 严格 JSON：``{"zh": {"abstract": str, "keywords": [str]}, "en": {...}}``

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Tuple``）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_LANGUAGE_PAIR = "zh-en"
SUPPORTED_LANGUAGE_PAIRS = ("zh-en",)
#: 每版关键词上限（超出截断，防 LLM 刷屏）。
MAX_KEYWORDS = 8

SYSTEM_BILINGUAL_ABSTRACT = (
    "你是一位资深学术论文摘要撰写者。根据给定的论文稿件，独立撰写中文与英文两版摘要及关键词。\n"
    "硬约束：\n"
    "1. 两版摘要分别用目标语言从零撰写，不要逐字翻译；结构对齐（背景 / 目的 / 方法 / 发现 / 意义）\n"
    "2. 摘要正文不使用引用标记（不要出现 [cite:key]）\n"
    "3. 中文摘要 200-300 字；英文摘要 150-250 词；每版关键词 3-6 个\n"
    "4. 只返回严格 JSON（不要 markdown 代码块，不要额外解释）：\n"
    '{"zh": {"abstract": "<中文摘要>", "keywords": ["<关键词>", "..."]}, '
    '"en": {"abstract": "<English abstract>", "keywords": ["<keyword>", "..."]}}\n'
)

_FENCE_PREFIX_RE = re.compile(r"^```\s*(?:json)?\s*", re.IGNORECASE)
_FENCE_SUFFIX_RE = re.compile(r"\s*```\s*$")
_KEYWORD_SPLIT_RE = re.compile(r"[,，;；、\n]")


@dataclass(frozen=True)
class AbstractVersion:
    """单语言摘要版本（正文 + 关键词）。"""

    abstract: str
    keywords: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {"abstract": self.abstract, "keywords": list(self.keywords)}


@dataclass(frozen=True)
class BilingualAbstract:
    """双语摘要对（独立撰写、结构对齐）。"""

    language_pair: str
    zh: AbstractVersion
    en: AbstractVersion

    def to_dict(self) -> Dict[str, Any]:
        return {
            "language_pair": self.language_pair,
            "zh": self.zh.to_dict(),
            "en": self.en.to_dict(),
        }


def validate_language_pair(language_pair: str) -> str:
    """校验并规范化输出语言对（当前仅支持 ``zh-en``）。"""
    pair = (language_pair or "").strip().lower()
    if pair not in SUPPORTED_LANGUAGE_PAIRS:
        raise ValueError(
            "不支持的 language_pair: {!r}（支持: {}）".format(
                language_pair, ", ".join(SUPPORTED_LANGUAGE_PAIRS)
            )
        )
    return pair


def build_bilingual_abstract_messages(
    draft: str, language_pair: str = DEFAULT_LANGUAGE_PAIR
) -> List[Dict[str, str]]:
    """构造双语摘要对话的 messages。"""
    validate_language_pair(language_pair)
    user = "论文稿件：\n\n" + (draft or "").strip()
    return [
        {"role": "system", "content": SYSTEM_BILINGUAL_ABSTRACT},
        {"role": "user", "content": user},
    ]


def _strip_json_fence(text: str) -> str:
    stripped = (text or "").strip()
    stripped = _FENCE_PREFIX_RE.sub("", stripped)
    stripped = _FENCE_SUFFIX_RE.sub("", stripped)
    return stripped.strip()


def _parse_keywords(raw: Any) -> Tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        raw = _KEYWORD_SPLIT_RE.split(raw)
    if not isinstance(raw, (list, tuple)):  # noqa: UP038 — py38 兼容
        raise ValueError("keywords 必须是数组")
    result: List[str] = []
    seen = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        term = item.strip()
        if not term or term in seen:
            continue
        seen.add(term)
        result.append(term)
    return tuple(result[:MAX_KEYWORDS])


def _parse_version(data: Any, key: str) -> AbstractVersion:
    if not isinstance(data, dict):
        raise ValueError(f"缺少 {key} 摘要对象")
    raw_abstract = data.get("abstract")
    if not isinstance(raw_abstract, str):
        raise ValueError(f"{key} 摘要必须是字符串")
    abstract = raw_abstract.strip()
    if not abstract:
        raise ValueError(f"{key} 摘要为空")
    return AbstractVersion(
        abstract=abstract, keywords=_parse_keywords(data.get("keywords"))
    )


def normalize_bilingual_abstract(raw: Any) -> Optional[Dict[str, Any]]:
    """校验并规范化持久化的双语摘要 JSON；形状非法返回 None（读侧 fail-open）。"""
    if not isinstance(raw, dict):
        return None
    try:
        pair = validate_language_pair(
            str(raw.get("language_pair") or DEFAULT_LANGUAGE_PAIR)
        )
        zh = _parse_version(raw.get("zh"), "zh")
        en = _parse_version(raw.get("en"), "en")
    except ValueError:
        return None
    return BilingualAbstract(language_pair=pair, zh=zh, en=en).to_dict()


def parse_bilingual_abstract(
    raw: str, language_pair: str = DEFAULT_LANGUAGE_PAIR
) -> BilingualAbstract:
    """严格 JSON 解析双语摘要（容忍 ```json 围栏）；非法形状抛 ValueError。"""
    pair = validate_language_pair(language_pair)
    text = _strip_json_fence(raw)
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError(f"摘要 JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("摘要 JSON 必须是对象")
    return BilingualAbstract(
        language_pair=pair,
        zh=_parse_version(data.get("zh"), "zh"),
        en=_parse_version(data.get("en"), "en"),
    )


async def generate_bilingual_abstract(
    llm: Any, draft: str, language_pair: str = DEFAULT_LANGUAGE_PAIR
) -> BilingualAbstract:
    """调用 LLM 生成双语摘要；LLM 异常 / 空响应 / 解析失败统一抛 RuntimeError。"""
    pair = validate_language_pair(language_pair)
    messages = build_bilingual_abstract_messages(draft, pair)
    try:
        response = await llm.chat(messages=messages)
    except Exception as exc:  # noqa: BLE001 — LLM 调用失败统一转 RuntimeError
        raise RuntimeError(f"双语摘要生成失败: {exc}") from exc
    content = getattr(response, "content", None)
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("双语摘要生成失败: LLM 空响应")
    try:
        return parse_bilingual_abstract(content, pair)
    except ValueError as exc:
        raise RuntimeError(f"双语摘要解析失败: {exc}") from exc


__all__ = [
    "AbstractVersion",
    "BilingualAbstract",
    "DEFAULT_LANGUAGE_PAIR",
    "MAX_KEYWORDS",
    "SUPPORTED_LANGUAGE_PAIRS",
    "SYSTEM_BILINGUAL_ABSTRACT",
    "build_bilingual_abstract_messages",
    "generate_bilingual_abstract",
    "normalize_bilingual_abstract",
    "parse_bilingual_abstract",
    "validate_language_pair",
]
