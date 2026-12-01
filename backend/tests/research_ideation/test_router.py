"""研究构思 REST API 路由测试。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.research_ideation.agent import ResearchIdeationAgent
from backend.research_ideation.models import (
    IdeationSession,
    IdeationTurn,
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
    turns: tuple[IdeationTurn, ...] = (),
    brief: RQBrief | None = None,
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
