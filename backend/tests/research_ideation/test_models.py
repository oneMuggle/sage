import uuid
from datetime import datetime, timezone

import pytest

from backend.research_ideation.models import (
    IdeationSession,
    IdeationTurn,
    RQBrief,
    SeedLiterature,
    UserIntent,
)


def test_user_intent_enum_values():
    assert UserIntent.EXPLORING.value == "exploring"
    assert UserIntent.CONVERGING.value == "converging"
    assert UserIntent.BRIEF_READY.value == "brief_ready"


def test_user_intent_is_str_enum():
    assert isinstance(UserIntent.EXPLORING, str)
    assert UserIntent.EXPLORING == "exploring"


def test_seed_literature_creation():
    lit = SeedLiterature(
        title="大语言模型综述",
        authors=("张三", "李四"),
        year=2024,
        url="https://example.com/paper.pdf",
        relevance_note="覆盖 RAG 基础框架",
    )
    assert lit.title == "大语言模型综述"
    assert lit.authors == ("张三", "李四")
    assert lit.year == 2024


def test_seed_literature_optional_fields():
    lit = SeedLiterature(
        title="预印本",
        authors=("王五",),
        year=None,
        url=None,
        relevance_note="待验证",
    )
    assert lit.year is None
    assert lit.url is None


def test_seed_literature_is_frozen():
    lit = SeedLiterature(
        title="t", authors=("a",), year=None, url=None, relevance_note="n"
    )
    with pytest.raises(AttributeError):
        lit.title = "changed"  # type: ignore[misc]


def test_rq_brief_creation():
    seed = SeedLiterature(
        title="s", authors=("a",), year=2024, url=None, relevance_note="n"
    )
    brief = RQBrief(
        research_question="LLM 幻觉检测方法的效果如何？",
        hypotheses=("基于一致性的方法优于基于置信度的方法",),
        key_concepts=("LLM", "幻觉", "检测"),
        method_hints=("对照实验",),
        seed_literature=(seed,),
        user_intent="goal_oriented",
    )
    assert brief.research_question.startswith("LLM")
    assert len(brief.hypotheses) == 1
    assert brief.seed_literature[0].title == "s"
    assert brief.user_intent == "goal_oriented"


def test_rq_brief_is_frozen():
    brief = RQBrief(
        research_question="q",
        hypotheses=(),
        key_concepts=(),
        method_hints=(),
        seed_literature=(),
        user_intent="exploratory",
    )
    with pytest.raises(AttributeError):
        brief.research_question = "changed"  # type: ignore[misc]


def test_ideation_turn_creation():
    turn = IdeationTurn(role="user", content="我对 NLP 很感兴趣", turn_number=1)
    assert turn.role == "user"
    assert turn.turn_number == 1
    assert turn.detected_intent is None


def test_ideation_turn_with_detected_intent():
    turn = IdeationTurn(
        role="agent",
        content="可以具体说说方向吗？",
        turn_number=2,
        detected_intent="exploring",
    )
    assert turn.detected_intent == "exploring"


def test_ideation_session_creation():
    session_id = uuid.uuid4()
    session = IdeationSession(
        id=session_id,
        workspace_id="ws-1",
        status=UserIntent.EXPLORING,
        initial_direction="对自然语言处理感兴趣",
        turns=(),
        brief=None,
    )
    assert session.id == session_id
    assert session.status == UserIntent.EXPLORING
    assert session.turns == ()
    assert session.brief is None
    assert session.max_turns == 10
    assert session.created_at <= session.updated_at


def test_ideation_session_default_timestamps():
    session = IdeationSession(
        id=uuid.uuid4(),
        workspace_id=None,
        status=UserIntent.EXPLORING,
        initial_direction="方向",
        turns=(),
        brief=None,
    )
    assert session.created_at.tzinfo is not None
    assert session.updated_at.tzinfo is not None


def test_ideation_session_is_frozen():
    session = IdeationSession(
        id=uuid.uuid4(),
        workspace_id=None,
        status=UserIntent.EXPLORING,
        initial_direction="方向",
        turns=(),
        brief=None,
    )
    with pytest.raises(AttributeError):
        session.status = UserIntent.CONVERGING  # type: ignore[misc]


def test_ideation_session_with_full_conversation():
    turns = (
        IdeationTurn(role="user", content="我想做 NLP 方向", turn_number=1),
        IdeationTurn(role="agent", content="NLP 有哪些子方向感兴趣？", turn_number=2),
        IdeationTurn(
            role="user",
            content="文本生成，特别是幻觉问题",
            turn_number=3,
            detected_intent="converging",
        ),
    )
    session = IdeationSession(
        id=uuid.uuid4(),
        workspace_id=None,
        status=UserIntent.CONVERGING,
        initial_direction="NLP",
        turns=turns,
        brief=None,
    )
    assert len(session.turns) == 3
    assert session.turns[2].detected_intent == "converging"
    assert session.status == UserIntent.CONVERGING
