import tempfile
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.data.database import Database
from backend.research_ideation.models import (
    FalsificationPrediction,
    IdeaQuality,
    IdeaQualityAxis,
    IdeationSession,
    IdeationTurn,
    MethodLineageNode,
    NaiveBaseline,
    RQBrief,
    SeedLiterature,
    UserDirectionDisposition,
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


# ── P2-3：可证伪性与选题质量序列化往返 ─────────────────────────────────


def _full_brief() -> RQBrief:
    return RQBrief(
        research_question="检索增强能否降低长文本问答的幻觉率？",
        hypotheses=("接入检索增强后幻觉率下降",),
        key_concepts=("检索增强", "幻觉率"),
        method_hints=("对照实验",),
        seed_literature=(
            SeedLiterature(
                title="检索增强生成综述",
                authors=("张三",),
                year=2024,
                url="https://example.org/p2",
                relevance_note="基础框架",
                is_verified=True,
                verified_paper_key="p2",
                verified_url="https://example.org/p2",
            ),
        ),
        user_intent="goal_oriented",
        falsification_predictions=(
            FalsificationPrediction(
                minimal_experiment="在 200 条标注样本上对比有无检索增强",
                metric="幻觉率",
                expected_direction="decrease",
                load_bearing_variable="检索增强上下文",
                negative_control="改用 BM25 召回替代",
                executed=True,
                observed_direction="increase",
                observed_note="实测幻觉率反而上升",
            ),
        ),
        naive_baseline=NaiveBaseline(
            naive_approach="直接用 FAQ 检索",
            why_insufficient="覆盖率不足 30%，无法覆盖长尾问题",
        ),
        idea_quality=IdeaQuality(
            axes=(
                IdeaQualityAxis(
                    axis="A",
                    score=4,
                    evidence=("检索增强能否降低长文本问答的幻觉率？",),
                    rationale="问题重要",
                ),
                IdeaQualityAxis(axis="B", score=3, evidence=("对照实验",)),
                IdeaQualityAxis(axis="C", score=5, evidence=("接入检索增强后幻觉率下降",)),
            ),
            pairwise_wins=3,
            pairwise_losses=1,
        ),
    )


def test_seed_verification_fields_round_trip(repo):
    """P2-1 核验标记此前未持久化，回读会丢——本次修复。"""
    session = _make_session()
    repo.create(session)
    repo.update(replace(session, brief=_full_brief(), status=UserIntent.BRIEF_READY))

    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.brief is not None
    seed = loaded.brief.seed_literature[0]
    assert seed.is_verified is True
    assert seed.verified_paper_key == "p2"
    assert seed.verified_url == "https://example.org/p2"


def test_falsification_predictions_round_trip(repo):
    session = _make_session()
    repo.create(session)
    repo.update(replace(session, brief=_full_brief(), status=UserIntent.BRIEF_READY))

    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.brief is not None
    predictions = loaded.brief.falsification_predictions
    assert len(predictions) == 1
    prediction = predictions[0]
    assert prediction.minimal_experiment == "在 200 条标注样本上对比有无检索增强"
    assert prediction.metric == "幻觉率"
    assert prediction.expected_direction == "decrease"
    assert prediction.load_bearing_variable == "检索增强上下文"
    assert prediction.negative_control == "改用 BM25 召回替代"
    assert prediction.executed is True
    assert prediction.observed_direction == "increase"
    assert prediction.observed_note == "实测幻觉率反而上升"


def test_naive_baseline_round_trip(repo):
    session = _make_session()
    repo.create(session)
    repo.update(replace(session, brief=_full_brief(), status=UserIntent.BRIEF_READY))

    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.brief is not None
    baseline = loaded.brief.naive_baseline
    assert baseline is not None
    assert baseline.naive_approach == "直接用 FAQ 检索"
    assert baseline.why_insufficient == "覆盖率不足 30%，无法覆盖长尾问题"


def test_idea_quality_round_trip(repo):
    session = _make_session()
    repo.create(session)
    repo.update(replace(session, brief=_full_brief(), status=UserIntent.BRIEF_READY))

    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.brief is not None
    quality = loaded.brief.idea_quality
    assert quality is not None
    assert quality.pairwise_wins == 3
    assert quality.pairwise_losses == 1
    assert [axis.axis for axis in quality.axes] == ["A", "B", "C"]
    assert quality.axes[0].score == 4
    assert quality.axes[0].evidence == ("检索增强能否降低长文本问答的幻觉率？",)
    assert quality.axes[0].rationale == "问题重要"
    assert quality.axes[1].evidence == ("对照实验",)


def test_brief_without_new_fields_is_backward_compatible(repo):
    """旧 JSON 缺三个新键时，回读应回落为默认值而不是崩溃。"""
    session = _make_session()
    repo.create(session)
    legacy_brief = RQBrief(
        research_question="旧题目",
        hypotheses=(),
        key_concepts=(),
        method_hints=(),
        seed_literature=(),
        user_intent="exploratory",
    )
    repo.update(replace(session, brief=legacy_brief, status=UserIntent.BRIEF_READY))

    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.brief is not None
    assert loaded.brief.falsification_predictions == ()
    assert loaded.brief.naive_baseline is None
    assert loaded.brief.idea_quality is None


def test_brief_contract_fields_round_trip(repo):
    """M2 P1-4 契约字段必须完整落库/回读（不能静默回退默认值）。"""
    session = _make_session()
    repo.create(session)
    brief = RQBrief(
        research_question="图记忆增强检索",
        hypotheses=("假设",),
        key_concepts=("图记忆",),
        method_hints=("对照实验",),
        seed_literature=(),
        user_intent="goal_oriented",
        bottleneck_statement="长文本失效 [cite:p1] [cite:p2]",
        method_lineage=(
            MethodLineageNode(name="早期的图检索", age_years=20, provenance="retrieved"),
        ),
        user_direction="图记忆增强的检索",
        excluded_direction="纯提示工程",
        user_direction_disposition=UserDirectionDisposition(
            verdict="departed", reason="更强的对照设计"
        ),
    )
    repo.update(replace(session, brief=brief, status=UserIntent.BRIEF_READY))

    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.brief is not None
    assert loaded.brief.bottleneck_statement == "长文本失效 [cite:p1] [cite:p2]"
    assert loaded.brief.method_lineage == (
        MethodLineageNode(name="早期的图检索", age_years=20, provenance="retrieved"),
    )
    assert loaded.brief.user_direction == "图记忆增强的检索"
    assert loaded.brief.excluded_direction == "纯提示工程"
    assert loaded.brief.user_direction_disposition == UserDirectionDisposition(
        verdict="departed", reason="更强的对照设计"
    )


def test_update_persists_max_turns(repo):
    session = _make_session()
    repo.create(session)
    assert session.max_turns == 10
    extended = replace(session, max_turns=15)
    repo.update(extended)
    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.max_turns == 15
