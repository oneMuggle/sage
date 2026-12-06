"""大纲生成（OutlineArchitect）：模板选择 + 大纲结构。

三层模板选择：① 用户显式指定 → ② LLM 选（廉价分类）→ ③ 规则兜底。

四层文献绑定：
1. 候选集 = passport 全量文献卡片；> 30 篇按关键词 Jaccard 取 top 30
2. LLM 为每节分配 source_keys → 服务端强校验：池外 key 丢弃并记 rejected_keys
3. 模板 min_sources 未满足 → 关键词重合度确定性补齐（本节暂不实现，留给 PR B 后补）
4. passport 的 outline.json 里已有 sections[].source_keys → 同名节取并集作为候选
"""

from __future__ import annotations

import dataclasses
import json
import logging
from typing import Any, Dict, List, Optional, Set

from backend.literature.pipeline_models import validate_section_id
from backend.research_ideation.models import RQBrief
from backend.research_writing.models import (
    PaperTemplate,
    SectionPlan,
    WritingOutline,
    WritingSession,
)
from backend.research_writing.prompts import (
    build_outline_generation_messages,
    build_template_selection_messages,
)
from backend.research_writing.templates import get_template, list_templates

log = logging.getLogger(__name__)


class OutlineArchitect:
    """写作大纲生成器。"""

    def __init__(self, llm) -> None:
        self.llm = llm

    async def select_template(
        self,
        brief: RQBrief,
        papers,
    ) -> str:
        """三层模板选择：显式指定（由 router 处理）→ LLM → 规则兜底。"""
        try:
            template_ids = [t.id for t in list_templates()]
            messages = build_template_selection_messages(brief, template_ids)
            response = await self.llm.chat(messages=messages)
            content = response.content.strip()
            data = json.loads(content)
            tid = str(data.get("template_id", ""))
            get_template(tid)
            log.debug("LLM 选定模板: %s", tid)
            return tid
        except (json.JSONDecodeError, ValueError, KeyError) as exc:
            log.warning("LLM 模板选择失败，回退规则: %s", exc)
            return _rule_based_select(brief)

    async def generate_outline(
        self,
        session: WritingSession,
        brief: RQBrief,
        template: PaperTemplate,
        papers,
        outline_hint: Optional[Dict[str, Any]] = None,
        claims=None,
    ) -> WritingOutline:
        """调用 LLM 生成大纲，并强校验 source_keys。"""
        messages = build_outline_generation_messages(
            brief,
            template,
            papers,
            outline_hint=outline_hint,
            claims=claims,
        )
        response = await self.llm.chat(messages=messages)
        try:
            data = json.loads(response.content.strip())
        except json.JSONDecodeError as exc:
            log.error("LLM 大纲解析失败: %s", exc)
            raise RuntimeError(f"大纲生成返回非法 JSON: {exc}") from exc

        paper_keys = {paper.paper_key for paper in papers}
        sections: List[SectionPlan] = []
        rejected: Set[str] = set()
        raw_sections = data.get("sections") or []
        for idx, item in enumerate(raw_sections):
            plan = _parse_section_plan(item, idx)
            valid_keys = [key for key in plan.source_keys if key in paper_keys]
            if tuple(valid_keys) != plan.source_keys:
                rejected.update(set(plan.source_keys) - set(valid_keys))
                plan = dataclasses.replace(plan, source_keys=tuple(valid_keys))
            sections.append(plan)

        title = str(data.get("title") or session.title).strip() or session.title
        return WritingOutline(
            title=title,
            sections=tuple(sections),
            rejected_keys=tuple(sorted(rejected)),
        )


def _rule_based_select(brief: RQBrief) -> str:
    """确定性规则兜底：method_hints / hypotheses 关键词匹配。"""
    hints = " ".join(brief.method_hints)
    hypotheses = " ".join(brief.hypotheses)
    if any(keyword in hints for keyword in ("实验", "问卷", "实证", "统计", "回归")):
        return "imrad"
    if any(keyword in hints for keyword in ("案例", "个案", "田野")):
        return "case_study"
    if brief.hypotheses and any(
        keyword in hypotheses for keyword in ("概念化", "机制", "框架")
    ):
        return "theoretical"
    return "literature_review"


def _parse_section_plan(item: Any, index: int) -> SectionPlan:
    if not isinstance(item, dict):
        raise ValueError(f"大纲 section 必须是对象，得到 {type(item).__name__}")
    section_id = str(item.get("id", "")).strip()
    if not validate_section_id(section_id):
        raise ValueError(f"大纲 section id 非法: {section_id!r}")
    title = str(item.get("title", "")).strip()
    summary = str(item.get("summary", "")).strip()
    raw_keys = item.get("source_keys") or ()
    if not isinstance(raw_keys, (list, tuple)):  # noqa: UP038
        raise ValueError(f"大纲 section {section_id}.source_keys 必须是数组")
    keys = tuple(str(key) for key in raw_keys)
    return SectionPlan(
        id=section_id,
        title=title,
        summary=summary,
        source_keys=keys,
        order=index,
    )
