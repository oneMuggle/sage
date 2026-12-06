import json
import tempfile
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.core.legacy.llm_client import LLMResponse
from backend.data.database import Database
from backend.research_ideation.agent import ResearchIdeationAgent
from backend.research_ideation.models import UserIntent
from backend.research_ideation.store import IdeationSessionRepository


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


def _make_llm_client(response_text: str) -> MagicMock:
    client = MagicMock()
    client.chat = AsyncMock(return_value=LLMResponse(content=response_text))
    return client


@pytest.mark.asyncio()
async def test_start_creates_session_with_first_turn(repo):
    llm_client = _make_llm_client("你好！你对哪个方向感兴趣？")
    agent = ResearchIdeationAgent(llm_client, repo)

    session = await agent.start("NLP 幻觉检测")

    assert session.status == UserIntent.EXPLORING
    assert session.initial_direction == "NLP 幻觉检测"
    assert len(session.turns) == 1
    assert session.turns[0].role == "agent"
    assert session.turns[0].content == "你好！你对哪个方向感兴趣？"
    assert session.turns[0].turn_number == 1


@pytest.mark.asyncio()
async def test_start_persists_session(repo):
    llm_client = _make_llm_client("导师问候")
    agent = ResearchIdeationAgent(llm_client, repo)

    session = await agent.start("方向")

    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.initial_direction == "方向"
    assert len(loaded.turns) == 1


@pytest.mark.asyncio()
async def test_turn_appends_user_and_agent(repo):
    llm_client = _make_llm_client("导师回复")
    agent = ResearchIdeationAgent(llm_client, repo)
    session = await agent.start("方向")

    updated = await agent.turn(session.id, "我想做幻觉检测")

    assert len(updated.turns) == 3
    assert updated.turns[1].role == "user"
    assert updated.turns[1].content == "我想做幻觉检测"
    assert updated.turns[2].role == "agent"
    assert updated.turns[2].content == "导师回复"


@pytest.mark.asyncio()
async def test_turn_nonexistent_session_raises(repo):
    llm_client = _make_llm_client("回复")
    agent = ResearchIdeationAgent(llm_client, repo)
    with pytest.raises(ValueError, match="not found"):
        await agent.turn(uuid.uuid4(), "消息")


@pytest.mark.asyncio()
async def test_turn_on_finalized_session_raises(repo):
    llm_client = _make_llm_client("回复")
    agent = ResearchIdeationAgent(llm_client, repo)
    session = await agent.start("方向")
    from dataclasses import replace
    finalized = replace(session, status=UserIntent.BRIEF_READY)
    repo.update(finalized)

    with pytest.raises(RuntimeError, match="finalized"):
        await agent.turn(session.id, "消息")


@pytest.mark.asyncio()
async def test_finalize_generates_brief(repo):
    brief_json = json.dumps({
        "research_question": "如何检测 LLM 幻觉？",
        "hypotheses": ["一致性方法有效"],
        "key_concepts": ["LLM", "幻觉"],
        "method_hints": ["对照实验"],
        "seed_literature": [
            {
                "title": "综述",
                "authors": ["张三"],
                "year": 2024,
                "url": None,
                "relevance_note": "基础框架",
            }
        ],
        "user_intent": "goal_oriented",
    })
    llm_client = _make_llm_client(brief_json)
    agent = ResearchIdeationAgent(llm_client, repo)
    session = await agent.start("方向")

    finalized = await agent.finalize(session.id)

    assert finalized.status == UserIntent.BRIEF_READY
    assert finalized.brief is not None
    assert finalized.brief.research_question == "如何检测 LLM 幻觉？"
    assert len(finalized.brief.seed_literature) == 1
    assert finalized.brief.seed_literature[0].authors == ("张三",)


@pytest.mark.asyncio()
async def test_finalize_invalid_json_raises(repo):
    llm_client = _make_llm_client("not valid json")
    agent = ResearchIdeationAgent(llm_client, repo)
    session = await agent.start("方向")

    with pytest.raises(RuntimeError, match="LLM failed"):
        await agent.finalize(session.id)


@pytest.mark.asyncio()
async def test_finalize_already_final_returns_same(repo):
    brief_json = json.dumps({
        "research_question": "q",
        "hypotheses": [],
        "key_concepts": [],
        "method_hints": [],
        "seed_literature": [],
        "user_intent": "exploratory",
    })
    llm_client = _make_llm_client(brief_json)
    agent = ResearchIdeationAgent(llm_client, repo)
    session = await agent.start("方向")
    await agent.finalize(session.id)

    second_final = await agent.finalize(session.id)
    assert second_final.brief is not None
    assert llm_client.chat.call_count == 2


@pytest.mark.asyncio()
async def test_finalize_verifies_seed_literature_against_workspace(repo, tmp_path):
    papers_path = tmp_path / ".sage" / "literature_runs" / "run1" / "papers.jsonl"
    papers_path.parent.mkdir(parents=True)
    papers_path.write_text(
        json.dumps(
            {
                "paper_key": "p2",
                "title": "检索增强生成综述",
                "authors": ["张三"],
                "year": "2024",
                "url": "https://example.org/p2",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    brief_json = json.dumps(
        {
            "research_question": "q",
            "hypotheses": [],
            "key_concepts": [],
            "method_hints": [],
            "seed_literature": [
                {
                    "title": "检索增强生成综述",
                    "authors": [],
                    "year": None,
                    "url": None,
                    "relevance_note": "相关",
                },
                {
                    "title": "Quantum Computing Survey",
                    "authors": [],
                    "year": None,
                    "url": None,
                    "relevance_note": "",
                },
            ],
            "user_intent": "exploratory",
        },
        ensure_ascii=False,
    )
    llm_client = _make_llm_client(brief_json)
    agent = ResearchIdeationAgent(llm_client, repo)
    session = await agent.start("方向", workspace_id=str(tmp_path))

    finalized = await agent.finalize(session.id)

    seeds = finalized.brief.seed_literature
    assert seeds[0].is_verified is True
    assert seeds[0].verified_paper_key == "p2"
    assert seeds[0].url == "https://example.org/p2"
    assert seeds[0].year == 2024
    assert seeds[1].is_verified is False


@pytest.mark.asyncio()
async def test_finalize_without_workspace_keeps_seeds_unverified(repo):
    brief_json = json.dumps(
        {
            "research_question": "q",
            "hypotheses": [],
            "key_concepts": [],
            "method_hints": [],
            "seed_literature": [
                {
                    "title": "检索增强生成综述",
                    "authors": [],
                    "year": None,
                    "url": None,
                    "relevance_note": "",
                }
            ],
            "user_intent": "exploratory",
        },
        ensure_ascii=False,
    )
    llm_client = _make_llm_client(brief_json)
    agent = ResearchIdeationAgent(llm_client, repo)
    session = await agent.start("方向")

    finalized = await agent.finalize(session.id)

    assert finalized.brief.seed_literature[0].is_verified is False
