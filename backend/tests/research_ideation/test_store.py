import tempfile
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.data.database import Database
from backend.research_ideation.models import (
    IdeationSession,
    IdeationTurn,
    RQBrief,
    SeedLiterature,
    UserIntent,
)
from backend.research_ideation.store import IdeationSessionRepository


def _dt(day: int, hour: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=timezone.utc)  # noqa: UP017


@pytest.fixture()
def db():
    with tempfile.TemporaryDirectory() as tmpdir:
        database = Database(str(Path(tmpdir) / "test.db"))
        database.init_db()
        try:
            yield database
        finally:
            database.close()


@pytest.fixture()
def repo(db):
    repository = IdeationSessionRepository(db)
    repository.ensure_schema()
    return repository


def _make_session(**overrides) -> IdeationSession:
    defaults = {
        "id": uuid.uuid4(),
        "workspace_id": None,
        "status": UserIntent.EXPLORING,
        "initial_direction": "NLP 幻觉检测",
        "turns": (),
        "brief": None,
    }
    defaults.update(overrides)
    return IdeationSession(**defaults)


def test_create_and_get(repo):
    session = _make_session()
    repo.create(session)
    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.id == session.id
    assert loaded.initial_direction == "NLP 幻觉检测"
    assert loaded.status == UserIntent.EXPLORING
    assert loaded.max_turns == 10


def test_get_nonexistent_returns_none(repo):
    assert repo.get(uuid.uuid4()) is None


def test_update_status(repo):
    session = _make_session()
    repo.create(session)
    updated = replace(session, status=UserIntent.CONVERGING)
    repo.update(updated)
    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.status == UserIntent.CONVERGING


def test_update_with_turns(repo):
    session = _make_session()
    repo.create(session)
    turns = (
        IdeationTurn(role="user", content="我想做 NLP", turn_number=1),
        IdeationTurn(role="agent", content="NLP 有哪些子方向？", turn_number=2),
    )
    updated = replace(session, turns=turns)
    repo.update(updated)
    loaded = repo.get(session.id)
    assert loaded is not None
    assert len(loaded.turns) == 2
    assert loaded.turns[0].content == "我想做 NLP"
    assert loaded.turns[1].detected_intent is None


def test_update_with_brief(repo):
    session = _make_session()
    repo.create(session)
    brief = RQBrief(
        research_question="LLM 幻觉检测的效果如何？",
        hypotheses=("一致性方法更优",),
        key_concepts=("LLM", "幻觉"),
        method_hints=("对照实验",),
        seed_literature=(
            SeedLiterature(
                title="综述",
                authors=("张三",),
                year=2024,
                url=None,
                relevance_note="基础框架",
            ),
        ),
        user_intent="goal_oriented",
    )
    updated = replace(session, brief=brief, status=UserIntent.BRIEF_READY)
    repo.update(updated)
    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.brief is not None
    assert loaded.brief.research_question == "LLM 幻觉检测的效果如何？"
    assert len(loaded.brief.seed_literature) == 1
    assert loaded.brief.seed_literature[0].authors == ("张三",)
    assert loaded.status == UserIntent.BRIEF_READY


def test_update_nonexistent_raises(repo):
    session = _make_session()
    with pytest.raises(ValueError, match="not found"):
        repo.update(session)


def test_turn_with_detected_intent_round_trip(repo):
    session = _make_session()
    repo.create(session)
    turns = (
        IdeationTurn(
            role="user",
            content="我想好了，就做幻觉检测",
            turn_number=3,
            detected_intent="converging",
        ),
    )
    updated = replace(session, turns=turns, status=UserIntent.CONVERGING)
    repo.update(updated)
    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.turns[0].detected_intent == "converging"
    assert loaded.status == UserIntent.CONVERGING
