"""分节写作：生成带引用的章节草稿 + 确定性引用核验。

引用格式约定为 ``[cite:paper_key]``；生成出的正文必须只引用
``SectionPlan.source_keys`` 白名单内的文献。核验是确定性的（正则提取），
不依赖 LLM：未知 key、min_sources 不足都会记录 findings，供 confirm 门禁使用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from backend.research_writing.prompts import build_section_writing_messages

CITATION_RE = re.compile(r"\[cite:([A-Za-z0-9_-]+)\]")
_CJK_RE = re.compile(r"[一-鿿]")


def extract_citation_keys(text: str) -> Tuple[str, ...]:
    """按出现顺序提取 [cite:key]，去重。"""
    seen = set()
    keys = []
    for match in CITATION_RE.finditer(text or ""):
        key = match.group(1)
        if key in seen:
            continue
        seen.add(key)
        keys.append(key)
    return tuple(keys)


def count_words(text: str) -> int:
    """与前端一致的粗略字数：CJK 逐字 + 非 CJK 按空白分词。"""
    content = text or ""
    cjk = len(_CJK_RE.findall(content))
    rest = _CJK_RE.sub(" ", content)
    return cjk + len([word for word in rest.split() if word])


def verify_section_citations(
    text: str,
    allowed_keys,
    requires_citations: bool = True,
    min_sources: int = 1,
) -> Dict[str, Any]:
    """确定性引用核验：未知 key + min_sources。"""
    allowed = set(allowed_keys or ())
    keys = extract_citation_keys(text)
    unknown = [key for key in keys if key not in allowed]
    valid = [key for key in keys if key in allowed]
    min_sources_ok = (not requires_citations) or len(valid) >= max(min_sources, 0)
    return {
        "citation_keys": list(keys),
        "unknown_keys": unknown,
        "valid_keys": valid,
        "requires_citations": bool(requires_citations),
        "min_sources": int(min_sources),
        "min_sources_ok": bool(min_sources_ok),
        "ok": not unknown and bool(min_sources_ok),
    }


@dataclass(frozen=True)
class SectionDraft:
    """单节生成结果：正文 + 字数 + 确定性核验。"""

    content: str
    word_count: int
    verification: Dict[str, Any]


class SectionWriter:
    """按大纲章节生成带引用正文（LLM 只负责写作，核验由代码完成）。"""

    def __init__(self, llm) -> None:
        self.llm = llm

    async def generate(
        self,
        brief,
        plan,
        template_section=None,
        papers=(),
        claims=None,
        extra_instruction: Optional[str] = None,
        fulltext_hits=(),
        style_profile=None,
    ) -> SectionDraft:
        messages = build_section_writing_messages(
            brief,
            plan,
            template_section=template_section,
            papers=papers,
            claims=claims,
            fulltext_hits=fulltext_hits,
            style_profile=style_profile,
        )
        if extra_instruction:
            messages[-1]["content"] += "\n\n## 修订要求\n" + extra_instruction
        response = await self.llm.chat(messages=messages)
        content = (response.content or "").strip()

        requires = (
            template_section.requires_citations
            if template_section is not None
            else True
        )
        min_sources = (
            template_section.min_sources if template_section is not None else 1
        )
        verification = verify_section_citations(
            content,
            plan.source_keys,
            requires_citations=requires,
            min_sources=min_sources,
        )
        return SectionDraft(
            content=content,
            word_count=count_words(content),
            verification=verification,
        )


__all__ = [
    "CITATION_RE",
    "SectionDraft",
    "SectionWriter",
    "count_words",
    "extract_citation_keys",
    "verify_section_citations",
]
