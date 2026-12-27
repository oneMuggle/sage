"""研究构思 REST API 路由测试。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional, Tuple
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.research_ideation.agent import ResearchIdeationAgent
from backend.research_ideation.models import (
    FalsificationPrediction,
    IdeaQuality,
    IdeaQualityAxis,
    IdeationSession,
    IdeationTurn,
    NaiveBaseline,
    RQBrief,
    SeedLiterature,
    UserIntent,
)
from backend.research_ideation.router import create_ideation_router
from backend.research_ideation.store import IdeationSessionRepository


@pytest.fixture()
def mock_repo():
    return MagicMock(spec=IdeationSessionRepository)


@pytest.fixture()
def mock_agent():
    agent = MagicMock(spec=ResearchIdeationAgent)
    agent.start = AsyncMock()
    agent.turn = AsyncMock()
    agent.finalize = AsyncMock()
    agent.extend = AsyncMock()
    return agent


@pytest.fixture()
def client(mock_repo, mock_agent):
    app = FastAPI()
    app.include_router(
        create_ideation_router(lambda: mock_repo, lambda: mock_agent)
    )
    return TestClient(app)


def _session(
    *,
    status: UserIntent = UserIntent.EXPLORING,
    turns: Tuple[IdeationTurn, ...] = (),
    brief: Optional[RQBrief] = None,
) -> IdeationSession:
    return IdeationSession(
        id=uuid.uuid4(),
        workspace_id=None,
        status=status,
        initial_direction="NLP 幻觉检测",
        turns=turns,
        brief=brief,
        created_at=datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc),  # noqa: UP017
        updated_at=datetime(2026, 12, 1, 8, 5, 0, tzinfo=timezone.utc),  # noqa: UP017
    )


def test_start_success(client, mock_agent):
    session = _session()
    mock_agent.start.return_value = session
    response = client.post(
        "/api/v1/research-ideation/start",
        json={"initial_direction": "NLP 幻觉检测"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["initial_direction"] == "NLP 幻觉检测"
    assert data["status"] == "exploring"
    mock_agent.start.assert_called_once()


def test_start_with_workspace_id(client, mock_agent):
    session = _session()
    mock_agent.start.return_value = session
    response = client.post(
        "/api/v1/research-ideation/start",
        json={
            "initial_direction": "NLP 幻觉检测",
            "workspace_id": "ws-123",
        },
    )
    assert response.status_code == 200
    call_kwargs = mock_agent.start.call_args.kwargs
    assert call_kwargs["workspace_id"] == "ws-123"


def test_turn_success(client, mock_agent):
    session_id = uuid.uuid4()
    session = _session(
        turns=(
            IdeationTurn(
                role="user",
                content="我想做幻觉检测",
                turn_number=1,
            ),
        )
    )
    mock_agent.turn.return_value = session
    response = client.post(
        "/api/v1/research-ideation/turn",
        json={
            "session_id": str(session_id),
            "user_message": "我想做幻觉检测",
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert len(data["turns"]) == 1
    assert data["turns"][0]["content"] == "我想做幻觉检测"
    mock_agent.turn.assert_called_once()


def test_turn_invalid_session_id_returns_400(client):
    response = client.post(
        "/api/v1/research-ideation/turn",
        json={
            "session_id": "not-a-uuid",
            "user_message": "消息",
        },
    )
    assert response.status_code == 400


def test_turn_session_not_found_returns_404(client, mock_agent):
    mock_agent.turn.side_effect = ValueError("session not found")
    response = client.post(
        "/api/v1/research-ideation/turn",
        json={
            "session_id": str(uuid.uuid4()),
            "user_message": "消息",
        },
    )
    assert response.status_code == 404


def test_turn_on_finalized_session_returns_409(client, mock_agent):
    mock_agent.turn.side_effect = RuntimeError("session is finalized")
    response = client.post(
        "/api/v1/research-ideation/turn",
        json={
            "session_id": str(uuid.uuid4()),
            "user_message": "消息",
        },
    )
    assert response.status_code == 409


def test_finalize_success(client, mock_agent):
    brief = RQBrief(
        research_question="如何检测 LLM 幻觉？",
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
    session_id = uuid.uuid4()
    session = _session(
        status=UserIntent.BRIEF_READY,
        brief=brief,
    )
    mock_agent.finalize.return_value = session
    response = client.post(
        "/api/v1/research-ideation/finalize",
        json={"session_id": str(session_id)},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "brief_ready"
    assert data["brief"]["research_question"] == "如何检测 LLM 幻觉？"
    assert len(data["brief"]["seed_literature"]) == 1
    mock_agent.finalize.assert_called_once()


def test_finalize_invalid_session_id_returns_400(client):
    response = client.post(
        "/api/v1/research-ideation/finalize",
        json={"session_id": "not-a-uuid"},
    )
    assert response.status_code == 400


def test_finalize_session_not_found_returns_404(client, mock_agent):
    mock_agent.finalize.side_effect = ValueError("session not found")
    response = client.post(
        "/api/v1/research-ideation/finalize",
        json={"session_id": str(uuid.uuid4())},
    )
    assert response.status_code == 404


def test_finalize_llm_failed_returns_422(client, mock_agent):
    mock_agent.finalize.side_effect = RuntimeError("LLM failed")
    response = client.post(
        "/api/v1/research-ideation/finalize",
        json={"session_id": str(uuid.uuid4())},
    )
    assert response.status_code == 422


def test_get_session_success(client, mock_repo):
    session = _session()
    mock_repo.get.return_value = session
    response = client.get(f"/api/v1/research-ideation/{session.id}")
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(session.id)
    assert data["initial_direction"] == "NLP 幻觉检测"
    mock_repo.get.assert_called_once()


def test_get_session_not_found_returns_404(client, mock_repo):
    mock_repo.get.return_value = None
    response = client.get(f"/api/v1/research-ideation/{uuid.uuid4()}")
    assert response.status_code == 404


def test_session_response_serializes_turns(client, mock_agent):
    session_id = uuid.uuid4()
    session = _session(
        turns=(
            IdeationTurn(
                role="user",
                content="用户消息",
                turn_number=1,
                detected_intent=None,
            ),
            IdeationTurn(
                role="agent",
                content="导师回复",
                turn_number=2,
                detected_intent="converging",
            ),
        )
    )
    mock_agent.turn.return_value = session
    response = client.post(
        "/api/v1/research-ideation/turn",
        json={
            "session_id": str(session_id),
            "user_message": "用户消息",
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert len(data["turns"]) == 2
    assert data["turns"][0]["role"] == "user"
    assert data["turns"][0]["detected_intent"] is None
    assert data["turns"][1]["role"] == "agent"
    assert data["turns"][1]["detected_intent"] == "converging"


def test_session_response_serializes_brief(client, mock_agent):
    brief = RQBrief(
        research_question="研究问题",
        hypotheses=("假设1", "假设2"),
        key_concepts=("概念1",),
        method_hints=("方法1", "方法2"),
        seed_literature=(
            SeedLiterature(
                title="文献1",
                authors=("作者1", "作者2"),
                year=2024,
                url="https://example.com/paper1",
                relevance_note="相关度高",
            ),
        ),
        user_intent="exploratory",
    )
    session = _session(status=UserIntent.BRIEF_READY, brief=brief)
    mock_agent.finalize.return_value = session
    response = client.post(
        "/api/v1/research-ideation/finalize",
        json={"session_id": str(uuid.uuid4())},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["brief"]["research_question"] == "研究问题"
    assert data["brief"]["hypotheses"] == ["假设1", "假设2"]
    assert data["brief"]["key_concepts"] == ["概念1"]
    assert data["brief"]["method_hints"] == ["方法1", "方法2"]
    assert len(data["brief"]["seed_literature"]) == 1
    assert data["brief"]["seed_literature"][0]["title"] == "文献1"
    assert data["brief"]["seed_literature"][0]["authors"] == ["作者1", "作者2"]
    assert data["brief"]["seed_literature"][0]["year"] == 2024
    assert data["brief"]["seed_literature"][0]["url"] == "https://example.com/paper1"
    assert data["brief"]["seed_literature"][0]["relevance_note"] == "相关度高"
    assert data["brief"]["user_intent"] == "exploratory"


# ── P2-3：选题质量门禁报告 ─────────────────────────────────────────────


def _quality_brief(**overrides) -> RQBrief:
    payload = {
        "research_question": "检索增强能否降低长文本问答的幻觉率？",
        "hypotheses": ("接入检索增强后幻觉率下降",),
        "key_concepts": ("检索增强",),
        "method_hints": ("对照实验",),
        "seed_literature": (),
        "user_intent": "goal_oriented",
        "bottleneck_statement": "长文本下检索召回噪声大 [cite:p1]，上下文预算受限 [cite:p2]",
        "falsification_predictions": (
            FalsificationPrediction(
                minimal_experiment="在 200 条标注样本上对比有无检索增强",
                metric="幻觉率",
                expected_direction="decrease",
                load_bearing_variable="检索增强上下文",
                negative_control="改用 BM25 召回替代",
            ),
        ),
        "naive_baseline": NaiveBaseline(
            naive_approach="直接用 FAQ 检索",
            why_insufficient="覆盖率不足 30%",
        ),
        "idea_quality": IdeaQuality(
            axes=(
                IdeaQualityAxis(
                    axis="A",
                    score=4,
                    evidence=("检索增强能否降低长文本问答的幻觉率？",),
                ),
                IdeaQualityAxis(axis="B", score=4, evidence=("对照实验",)),
                IdeaQualityAxis(
                    axis="C", score=4, evidence=("接入检索增强后幻觉率下降",)
                ),
            ),
        ),
    }
    payload.update(overrides)
    return RQBrief(**payload)


def test_session_response_includes_quality_report(client, mock_agent):
    session = _session(status=UserIntent.BRIEF_READY, brief=_quality_brief())
    mock_agent.finalize.return_value = session
    response = client.post(
        "/api/v1/research-ideation/finalize",
        json={"session_id": str(uuid.uuid4())},
    )
    assert response.status_code == 200
    brief = response.json()["brief"]
    assert len(brief["falsification_predictions"]) == 1
    assert (
        brief["falsification_predictions"][0]["load_bearing_variable"]
        == "检索增强上下文"
    )
    assert brief["naive_baseline"]["naive_approach"] == "直接用 FAQ 检索"
    assert len(brief["idea_quality"]["axes"]) == 3
    report = brief["quality_report"]
    assert report["verdict"] == "pass"
    assert report["blocking"] is False
    assert report["issues"] == []
    assert report["scores"] == [
        {"axis": "A", "score": 4},
        {"axis": "B", "score": 4},
        {"axis": "C", "score": 4},
    ]


def test_quality_report_blocks_on_falsified_prediction(client, mock_agent):
    brief = _quality_brief(
        falsification_predictions=(
            FalsificationPrediction(
                minimal_experiment="在 200 条标注样本上对比有无检索增强",
                metric="幻觉率",
                expected_direction="decrease",
                load_bearing_variable="检索增强上下文",
                negative_control="改用 BM25 召回替代",
                executed=True,
                observed_direction="increase",
            ),
        )
    )
    session = _session(status=UserIntent.BRIEF_READY, brief=brief)
    mock_agent.finalize.return_value = session
    response = client.post(
        "/api/v1/research-ideation/finalize",
        json={"session_id": str(uuid.uuid4())},
    )
    assert response.status_code == 200
    report = response.json()["brief"]["quality_report"]
    assert report["verdict"] == "blocked"
    assert report["blocking"] is True
    assert any(
        issue["code"] == "falsified" and issue["blocking"]
        for issue in report["issues"]
    )


def test_quality_report_reports_advisory_issues(client, mock_agent):
    """缺可证伪性预测只提示、不阻塞。"""
    session = _session(
        status=UserIntent.BRIEF_READY,
        brief=_quality_brief(falsification_predictions=()),
    )
    mock_agent.finalize.return_value = session
    response = client.post(
        "/api/v1/research-ideation/finalize",
        json={"session_id": str(uuid.uuid4())},
    )
    assert response.status_code == 200
    report = response.json()["brief"]["quality_report"]
    assert report["blocking"] is False
    codes = [issue["code"] for issue in report["issues"]]
    assert "no_falsification_prediction" in codes


def test_quality_report_evidence_is_grounded_against_turns(client, mock_agent):
    """证据接地比对基准包含对话原文。"""
    brief = _quality_brief(
        idea_quality=IdeaQuality(
            axes=(
                IdeaQualityAxis(axis="A", score=4, evidence=("我关注长文本问答",)),
                IdeaQualityAxis(axis="B", score=4, evidence=("对照实验",)),
                IdeaQualityAxis(
                    axis="C", score=4, evidence=("接入检索增强后幻觉率下降",)
                ),
            ),
        )
    )
    session = _session(
        status=UserIntent.BRIEF_READY,
        brief=brief,
        turns=(IdeationTurn(role="user", content="我关注长文本问答", turn_number=1),),
    )
    mock_agent.finalize.return_value = session
    response = client.post(
        "/api/v1/research-ideation/finalize",
        json={"session_id": str(uuid.uuid4())},
    )
    assert response.status_code == 200
    report = response.json()["brief"]["quality_report"]
    codes = [issue["code"] for issue in report["issues"]]
    assert "evidence_not_grounded" not in codes
    assert report["verdict"] == "pass"


def test_start_passes_max_turns(client, mock_agent):
    session = _session()
    mock_agent.start.return_value = session
    response = client.post(
        "/api/v1/research-ideation/start",
        json={"initial_direction": "方向", "max_turns": 20},
    )
    assert response.status_code == 200
    assert mock_agent.start.call_args.kwargs["max_turns"] == 20


def test_start_rejects_out_of_range_max_turns(client):
    response = client.post(
        "/api/v1/research-ideation/start",
        json={"initial_direction": "方向", "max_turns": 3},
    )
    assert response.status_code == 422


def test_extend_success(client, mock_agent):
    session = _session()
    mock_agent.extend.return_value = session
    response = client.post(
        "/api/v1/research-ideation/extend",
        json={"session_id": str(session.id), "additional_turns": 5},
    )
    assert response.status_code == 200
    mock_agent.extend.assert_awaited_once()


def test_extend_conflict_returns_409(client, mock_agent):
    mock_agent.extend.side_effect = RuntimeError("Cannot extend a finalized session")
    response = client.post(
        "/api/v1/research-ideation/extend",
        json={"session_id": str(uuid.uuid4()), "additional_turns": 5},
    )
    assert response.status_code == 409


def test_extend_invalid_uuid_400_and_range_422(client):
    assert (
        client.post(
            "/api/v1/research-ideation/extend",
            json={"session_id": "not-a-uuid", "additional_turns": 5},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/research-ideation/extend",
            json={"session_id": str(uuid.uuid4()), "additional_turns": 0},
        ).status_code
        == 422
    )


def test_extend_not_found_returns_404(client, mock_agent):
    mock_agent.extend.side_effect = ValueError("Ideation session not found")
    response = client.post(
        "/api/v1/research-ideation/extend",
        json={"session_id": str(uuid.uuid4()), "additional_turns": 5},
    )
    assert response.status_code == 404


def test_session_response_exposes_max_turns_ceiling(client, mock_repo):
    session = _session()
    mock_repo.get.return_value = session
    response = client.get(f"/api/v1/research-ideation/{session.id}")
    assert response.status_code == 200
    assert response.json()["max_turns_ceiling"] == 40
