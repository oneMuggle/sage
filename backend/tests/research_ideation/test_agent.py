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


# ── P2-3：可证伪性 / naive baseline / 三轴评分的解析 ─────────────────────


def _brief_json_with_quality(**overrides) -> str:
    payload = {
        "research_question": "检索增强能否降低长文本问答的幻觉率？",
        "hypotheses": ["接入检索增强后幻觉率下降"],
        "key_concepts": ["检索增强"],
        "method_hints": ["对照实验"],
        "seed_literature": [],
        "user_intent": "goal_oriented",
        "falsification_predictions": [
            {
                "minimal_experiment": "在 200 条标注样本上对比有无检索增强",
                "metric": "幻觉率",
                "expected_direction": "decrease",
                "load_bearing_variable": "检索增强上下文",
                "negative_control": "改用 BM25 召回替代",
                "executed": False,
                "observed_direction": "",
                "observed_note": "",
            }
        ],
        "naive_baseline": {
            "naive_approach": "直接用 FAQ 检索",
            "why_insufficient": "覆盖率不足 30%",
        },
        "idea_quality": {
            "axes": [
                {
                    "axis": "A",
                    "score": 4,
                    "evidence": ["检索增强能否降低长文本问答的幻觉率？"],
                    "rationale": "问题重要",
                },
                {"axis": "B", "score": 4, "evidence": ["对照实验"]},
                {"axis": "C", "score": 4, "evidence": ["接入检索增强后幻觉率下降"]},
            ],
            "pairwise_wins": 3,
            "pairwise_losses": 1,
        },
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


@pytest.mark.asyncio()
async def test_finalize_parses_quality_blocks(repo):
    llm_client = _make_llm_client(_brief_json_with_quality())
    agent = ResearchIdeationAgent(llm_client, repo)
    session = await agent.start("方向")

    finalized = await agent.finalize(session.id)

    brief = finalized.brief
    assert brief is not None
    assert len(brief.falsification_predictions) == 1
    prediction = brief.falsification_predictions[0]
    assert prediction.load_bearing_variable == "检索增强上下文"
    assert prediction.executed is False
    assert brief.naive_baseline is not None
    assert brief.naive_baseline.naive_approach == "直接用 FAQ 检索"
    assert brief.idea_quality is not None
    assert [axis.axis for axis in brief.idea_quality.axes] == ["A", "B", "C"]
    assert brief.idea_quality.axes[0].evidence == ("检索增强能否降低长文本问答的幻觉率？",)
    assert brief.idea_quality.pairwise_wins == 3


@pytest.mark.asyncio()
async def test_finalize_missing_quality_blocks_is_tolerated(repo):
    """LLM 没产出三块内容时不应炸——门禁如实报"缺失"。"""
    llm_client = _make_llm_client(
        json.dumps(
            {
                "research_question": "q",
                "hypotheses": [],
                "key_concepts": [],
                "method_hints": [],
                "seed_literature": [],
                "user_intent": "exploratory",
            },
            ensure_ascii=False,
        )
    )
    agent = ResearchIdeationAgent(llm_client, repo)
    session = await agent.start("方向")

    finalized = await agent.finalize(session.id)

    brief = finalized.brief
    assert brief is not None
    assert brief.falsification_predictions == ()
    assert brief.naive_baseline is None
    assert brief.idea_quality is None


@pytest.mark.asyncio()
async def test_finalize_malformed_quality_blocks_is_tolerated(repo):
    llm_client = _make_llm_client(
        _brief_json_with_quality(
            falsification_predictions="不是列表",
            naive_baseline=["不是字典"],
            idea_quality={"axes": ["不是字典", {"axis": "A", "score": "四"}]},
        )
    )
    agent = ResearchIdeationAgent(llm_client, repo)
    session = await agent.start("方向")

    finalized = await agent.finalize(session.id)

    brief = finalized.brief
    assert brief is not None
    assert brief.falsification_predictions == ()
    assert brief.naive_baseline is None
    assert brief.idea_quality is not None
    assert len(brief.idea_quality.axes) == 1
    assert brief.idea_quality.axes[0].axis == "A"
    assert brief.idea_quality.axes[0].score == 0


@pytest.mark.asyncio()
async def test_finalize_parses_string_boolean_and_score(repo):
    """LLM 常把布尔写成字符串、分数写成中文数字——需按语义还原。"""
    llm_client = _make_llm_client(
        _brief_json_with_quality(
            falsification_predictions=[
                {
                    "minimal_experiment": "e",
                    "metric": "m",
                    "expected_direction": "decrease",
                    "load_bearing_variable": "v",
                    "negative_control": "c",
                    "executed": "true",
                    "observed_direction": "decrease",
                }
            ],
            idea_quality={
                "axes": [
                    {"axis": "A", "score": "4", "evidence": ["对照实验"]},
                    {"axis": "B", "score": 4, "evidence": ["对照实验"]},
                    {"axis": "C", "score": 4, "evidence": ["对照实验"]},
                ],
                "pairwise_wins": "2",
                "pairwise_losses": 0,
            },
        )
    )
    agent = ResearchIdeationAgent(llm_client, repo)
    session = await agent.start("方向")

    finalized = await agent.finalize(session.id)

    brief = finalized.brief
    assert brief is not None
    assert brief.falsification_predictions[0].executed is True
    assert brief.idea_quality is not None
    assert brief.idea_quality.axes[0].score == 4
    assert brief.idea_quality.pairwise_wins == 2


@pytest.mark.asyncio()
async def test_start_respects_max_turns(repo):
    agent = ResearchIdeationAgent(_make_llm_client("你好"), repo)

    session = await agent.start("方向", max_turns=20)

    assert session.max_turns == 20
    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.max_turns == 20


@pytest.mark.asyncio()
async def test_extend_persists_new_max_turns(repo):
    agent = ResearchIdeationAgent(_make_llm_client("你好"), repo)
    session = await agent.start("方向")
    assert session.max_turns == 10

    extended = await agent.extend(session.id, 5)

    assert extended.max_turns == 15
    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.max_turns == 15


@pytest.mark.asyncio()
async def test_extend_rejects_finalized_session(repo):
    from dataclasses import replace

    agent = ResearchIdeationAgent(_make_llm_client("你好"), repo)
    session = await agent.start("方向")
    finalized = replace(session, status=UserIntent.BRIEF_READY)
    repo.update(finalized)

    with pytest.raises(RuntimeError, match="finalized"):
        await agent.extend(session.id, 5)


@pytest.mark.asyncio()
async def test_extend_ceiling_rejected(repo):
    agent = ResearchIdeationAgent(_make_llm_client("你好"), repo)
    session = await agent.start("方向", max_turns=40)

    with pytest.raises(RuntimeError, match="exceed"):
        await agent.extend(session.id, 5)
