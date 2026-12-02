"""写作大纲生成的提示词：模板选择 + 大纲生成。

提示词硬约束：
- LLM 必须只返回严格 JSON（不要 markdown 代码块）
- 大纲生成时只给本节文献卡片 + 模板节信息（不给其他节正文，避免上下文膨胀）
- 提示词里明确禁止生成参考文献列表
"""

from __future__ import annotations

import json
from typing import Dict, List

from backend.research_ideation.models import RQBrief
from backend.research_writing.models import PaperTemplate

SYSTEM_TEMPLATE_SELECTION = (
    "你是一位资深学术写作顾问。根据给定的研究问题 brief 与候选论文模板列表，"
    "选择最合适的论文模板，并以严格 JSON 返回："
    '{"template_id": "<模板id>", "reason": "<选择理由，一句话>"}\n'
    "仅返回 JSON，不要额外解释。"
)

SYSTEM_OUTLINE_GENERATION = (
    "你是一位资深学术写作顾问。根据给定的研究问题 brief、论文模板与文献卡片列表，"
    "为论文生成详细大纲。每节必须包含标题、要点摘要与引用的文献 source_keys。\n\n"
    "返回严格 JSON（不要 markdown 代码块）：\n"
    "{\n"
    '  "title": "<论文总标题>",\n'
    '  "sections": [\n'
    "    {\n"
    '      "id": "<节 id，与模板一致>",\n'
    '      "title": "<节标题>",\n'
    '      "summary": "<本节要点，50-100 字>",\n'
    '      "source_keys": ["<paper_key>", ...]\n'
    "    }\n"
    "  ]\n"
    "}\n\n"
    "硬约束：\n"
    "1. sections 的 id 必须严格匹配模板节 id，顺序与模板一致\n"
    "2. source_keys 只能从给出的文献卡片 paper_key 中选择\n"
    "3. 每节 source_keys 数量至少满足 min_sources\n"
    "4. 不要生成参考文献列表\n"
    "仅返回 JSON。"
)


def build_template_selection_messages(
    brief: RQBrief,
    template_ids: List[str],
) -> List[Dict[str, str]]:
    """构造「模板选择」对话的 messages。"""
    user = _format_brief(brief)
    user += "\n\n候选模板: " + ", ".join(template_ids)
    return [
        {"role": "system", "content": SYSTEM_TEMPLATE_SELECTION},
        {"role": "user", "content": user},
    ]


def build_outline_generation_messages(
    brief: RQBrief,
    template: PaperTemplate,
    papers,
    outline_hint=None,
) -> List[Dict[str, str]]:
    """构造「大纲生成」对话的 messages。"""
    user = _format_brief(brief)
    user += "\n\n## 模板结构\n"
    for section in template.sections:
        user += (
            f"- {section.id}: {section.title}"
            f"（{section.target_words_min}-{section.target_words_max} 字，"
            f"最少引 {section.min_sources} 篇）\n"
        )
    user += "\n## 文献卡片\n"
    for paper in papers:
        year = paper.year or "?"
        venue = paper.venue or ""
        user += f"- [{paper.paper_key}] {paper.title} ({year}) {venue}\n"
    if outline_hint:
        user += "\n## 文献流水线先验（可参考）\n"
        user += json.dumps(outline_hint, ensure_ascii=False)
    return [
        {"role": "system", "content": SYSTEM_OUTLINE_GENERATION},
        {"role": "user", "content": user},
    ]


def _format_brief(brief: RQBrief) -> str:
    parts = [f"研究问题: {brief.research_question}"]
    if brief.hypotheses:
        parts.append("假设: " + ", ".join(brief.hypotheses))
    if brief.key_concepts:
        parts.append("关键概念: " + ", ".join(brief.key_concepts))
    if brief.method_hints:
        parts.append("方法提示: " + ", ".join(brief.method_hints))
    return "\n".join(parts)
