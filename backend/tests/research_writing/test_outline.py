"""OutlineArchitect 测试。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, List, Optional
from unittest.mock import AsyncMock

import pytest

from backend.research_ideation.models import RQBrief
from backend.research_writing.models import (
    PaperTemplate,
    SectionTemplate,
    WritingSession,
    WritingSessionStatus,
)
from backend.research_writing.outline import (
    OutlineArchitect,
    _parse_section_plan,
    _rule_based_select,
)


def _make_brief(**overrides) -> RQBrief:
    defaults = {
        "research_question": "大语言模型的幻觉检测",
        "hypotheses": (),
        "key_concepts": (),
        "method_hints": (),
        "seed_literature": (),
        "user_intent": "goal_oriented",
    }
    defaults.update(overrides)
    return RQBrief(**defaults)


def _make_paper(key: str, title: str = "Paper") -> Any:
    @dataclass
    class Paper:
        paper_key: str
        title: str
        year: Optional[int] = None
        venue: Optional[str] = None

    return Paper(paper_key=key, title=title)


def _make_template(
    tid: str = "imrad",
    sections: Optional[List[SectionTemplate]] = None,
) -> PaperTemplate:
    if sections is None:
        sections = [
            SectionTemplate(
                id="intro",
                title="引言",
                order=0,
                guidance="",
                target_words_min=100,
                target_words_max=500,
                requires_citations=True,
                min_sources=1,
            ),
        ]
    return PaperTemplate(
        id=tid,
        name="测试模板",
        description="desc",
        sections=tuple(sections),
    )


def _make_llm_response(content: str) -> Any:
    @dataclass
    class Response:
        content: str

    return Response(content=content)


@pytest.mark.asyncio()
async def test_select_template_llm_success():
    llm = AsyncMock()
    llm.chat.return_value = _make_llm_response(
        '{"template_id": "imrad", "reason": "实证研究"}'
    )
    agent = OutlineArchitect(llm)
    result = await agent.select_template(_make_brief(), [_make_paper("k1")])
    assert result == "imrad"


@pytest.mark.asyncio()
async def test_select_template_llm_fallback_to_rules():
    llm = AsyncMock()
    llm.chat.return_value = _make_llm_response("not json")
    agent = OutlineArchitect(llm)
    brief = _make_brief(method_hints=("实验", "统计"))
    result = await agent.select_template(brief, [_make_paper("k1")])
    assert result == "imrad"


def test_rule_based_select_imrad():
    brief = _make_brief(method_hints=("实验", "回归"))
    assert _rule_based_select(brief) == "imrad"


def test_rule_based_select_case_study():
    brief = _make_brief(method_hints=("案例", "田野"))
    assert _rule_based_select(brief) == "case_study"


def test_rule_based_select_theoretical():
    brief = _make_brief(hypotheses=("概念化理论 H1",), method_hints=())
    assert _rule_based_select(brief) == "theoretical"


def test_rule_based_select_default():
    brief = _make_brief()
    assert _rule_based_select(brief) == "literature_review"


@pytest.mark.asyncio()
async def test_generate_outline_success():
    llm = AsyncMock()
    llm.chat.return_value = _make_llm_response(
        '{"title": "论文标题", "sections": [{"id": "intro", "title": "引言",'
        ' "summary": "背景", "source_keys": ["k1"]}]}'
    )
    agent = OutlineArchitect(llm)

    session = WritingSession(
        id=uuid.uuid4(),
        workspace_id=None,
        workspace_path="/tmp/ws",
        ideation_session_id=None,
        passport_dir=None,
        template_id="imrad",
        title="原标题",
        status=WritingSessionStatus.DRAFTING,
        outline=None,
    )
    template = _make_template()
    papers = [_make_paper("k1")]

    outline = await agent.generate_outline(session, _make_brief(), template, papers)
    assert outline.title == "论文标题"
    assert len(outline.sections) == 1
    assert outline.sections[0].source_keys == ("k1",)
    assert outline.rejected_keys == ()


@pytest.mark.asyncio()
async def test_generate_outline_invalid_json():
    llm = AsyncMock()
    llm.chat.return_value = _make_llm_response("not valid json")
    agent = OutlineArchitect(llm)

    session = WritingSession(
        id=uuid.uuid4(),
        workspace_id=None,
        workspace_path="/tmp/ws",
        ideation_session_id=None,
        passport_dir=None,
        template_id="imrad",
        title="标题",
        status=WritingSessionStatus.DRAFTING,
        outline=None,
    )
    template = _make_template()

    with pytest.raises(RuntimeError, match="非法 JSON"):
        await agent.generate_outline(session, _make_brief(), template, [])


@pytest.mark.asyncio()
async def test_generate_outline_rejects_pool_external_keys():
    llm = AsyncMock()
    llm.chat.return_value = _make_llm_response(
        '{"title": "T", "sections": [{"id": "intro", "title": "I",'
        ' "summary": "S", "source_keys": ["k1", "FAKE_KEY"]}]}'
    )
    agent = OutlineArchitect(llm)

    session = WritingSession(
        id=uuid.uuid4(),
        workspace_id=None,
        workspace_path="/tmp/ws",
        ideation_session_id=None,
        passport_dir=None,
        template_id="imrad",
        title="标题",
        status=WritingSessionStatus.DRAFTING,
        outline=None,
    )
    template = _make_template()
    papers = [_make_paper("k1")]

    outline = await agent.generate_outline(session, _make_brief(), template, papers)
    assert outline.sections[0].source_keys == ("k1",)
    assert "FAKE_KEY" in outline.rejected_keys


def test_parse_section_plan_invalid_id():
    with pytest.raises(ValueError, match="非法"):
        _parse_section_plan({"id": "has space!", "title": "T", "summary": "S"}, 0)


def test_parse_section_plan_not_dict():
    with pytest.raises(ValueError, match="必须是对象"):
        _parse_section_plan("not a dict", 0)


def test_parse_section_plan_source_keys_not_list():
    with pytest.raises(ValueError, match="必须是数组"):
        _parse_section_plan(
            {"id": "intro", "title": "T", "summary": "S", "source_keys": "bad"}, 0
        )


def test_outline_prompt_includes_claims():
    from backend.research_writing.prompts import build_outline_generation_messages

    messages = build_outline_generation_messages(
        _make_brief(),
        _make_template(),
        [_make_paper("p1")],
        claims=[
            {"text": "幻觉率随温度上升", "verdict": "supported"},
            {"text": "x" * 200, "verdict": "flagged"},
        ],
    )
    user = messages[1]["content"]
    assert "已核验 claims" in user
    assert "[supported] 幻觉率随温度上升" in user
    assert "…" in user  # 超长 claim 被截断

    no_claims = build_outline_generation_messages(
        _make_brief(), _make_template(), [_make_paper("p1")]
    )
    assert "已核验 claims" not in no_claims[1]["content"]
