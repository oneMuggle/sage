"""选题构思服务：封装 LLM 调用，从文献摘要识别研究空白并生成选题卡片。"""

from __future__ import annotations

import json
<<<<<<< HEAD
from typing import Any, List, Tuple
=======
from typing import Any
>>>>>>> origin/main

from backend.research_project.models import Feasibility, ResearchGap, TopicCard
from backend.research_project.patterns import load_patterns

_GAP_SYSTEM_PROMPT = (
    "你是一名学术研究顾问。根据提供的文献摘要，识别研究空白（research gaps）。\n"
    "\n"
    "输出格式：严格 JSON 数组，每个元素包含：\n"
    '- "description": 研究空白描述（中文）\n'
    '- "evidence_refs": 支撑文献 ID 列表\n'
    '- "theme": 主题标签\n'
    "\n"
    "只输出 JSON，不要其他内容。"
)

_TOPIC_SYSTEM_PROMPT = (
    "你是一名学术研究顾问。根据研究空白，结合可用研究模式，生成选题卡片。\n"
    "\n"
    "可用研究模式：\n"
    "{patterns_desc}\n"
    "\n"
    "输出格式：严格 JSON 数组，每个元素包含：\n"
    '- "title": 选题标题\n'
    '- "research_question": 核心研究问题\n'
    '- "gap_evidence": 支撑研究空白的证据描述列表\n'
    '- "matched_pattern": 匹配的模式名称（必须是上述模式之一）\n'
    '- "feasibility": {{"data_access": "high/medium/low", '
    '"compute": "...", "expertise": "...", "time": "..."}}\n'
    '- "closest_prior_art": 最近似相关工作列表\n'
    '- "risk_notes": 潜在风险说明\n'
    "\n"
    "只输出 JSON，不要其他内容。"
)


class TopicSelectionService:
    """封装 LLM 调用：identify_gaps + generate_topic_cards。"""

    def __init__(self, llm_client: Any) -> None:
        self._llm = llm_client

<<<<<<< HEAD
    async def identify_gaps(self, literature_context: str) -> List[ResearchGap]:
=======
    async def identify_gaps(self, literature_context: str) -> list[ResearchGap]:
>>>>>>> origin/main
        """调用 LLM 从文献摘要中识别研究空白。"""
        response = await self._llm.chat(
            system=_GAP_SYSTEM_PROMPT,
            user=f"文献摘要：\n{literature_context}",
        )
        raw_items = json.loads(_extract_json(response))
        return [
            ResearchGap(
                description=item["description"],
                evidence_refs=_as_tuple(item.get("evidence_refs")),
                theme=item.get("theme", ""),
            )
            for item in raw_items
        ]

    async def generate_topic_cards(
        self,
<<<<<<< HEAD
        gaps: List[ResearchGap],
        domain_hint: str = "",
    ) -> List[TopicCard]:
=======
        gaps: list[ResearchGap],
        domain_hint: str = "",
    ) -> list[TopicCard]:
>>>>>>> origin/main
        """调用 LLM 根据研究空白 + 研究模式生成选题卡片。"""
        patterns = load_patterns()
        patterns_desc = "\n".join(f"- {p.name}: {p.description}" for p in patterns)
        gaps_text = "\n".join(
            f'- [{g.theme}] {g.description} ' f'(证据: {", ".join(g.evidence_refs)})' for g in gaps
        )
        domain_line = f"\n研究领域: {domain_hint}" if domain_hint else ""
        response = await self._llm.chat(
            system=_TOPIC_SYSTEM_PROMPT.format(patterns_desc=patterns_desc),
            user=f"研究空白:{gaps_text}{domain_line}\n\n请生成 3-5 个选题卡片。",
        )
        raw_items = json.loads(_extract_json(response))
        return [
            TopicCard(
                title=item["title"],
                research_question=item["research_question"],
                gap_evidence=_as_tuple(item.get("gap_evidence")),
                matched_pattern=item["matched_pattern"],
                feasibility=Feasibility(**item["feasibility"]),
                closest_prior_art=_as_tuple(item.get("closest_prior_art")),
                risk_notes=item.get("risk_notes", ""),
            )
            for item in raw_items
        ]


<<<<<<< HEAD
def _as_tuple(value: Any) -> Tuple[str, ...]:
=======
def _as_tuple(value: Any) -> tuple[str, ...]:
>>>>>>> origin/main
    """把 LLM 返回的 list-ish 字段归一化为 tuple；标量字符串包成单元素元组。"""
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


def _strip_fence(text: str) -> str:
    """去掉 markdown 代码块围栏，返回围栏内的内容（可带前置说明文字）。"""
    first = text.find("```")
    newline = text.find("\n", first)
    body_start = newline + 1 if newline != -1 else first + 3
    close = text.find("```", body_start)
    return text[body_start:close] if close != -1 else text[body_start:]


def _extract_json(text: str) -> str:
    """从 LLM 响应中提取 JSON 数组（兼容前置说明文字 + markdown 代码块包裹）。"""
    text = text.strip()
    if "```" in text:
        text = _strip_fence(text)
    start = text.find("[")
    end = text.rfind("]")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text.strip()
