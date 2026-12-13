"""写作路由测试。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional, Tuple
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.research_writing.models import (
    PaperTemplate,
    SectionPlan,
    SectionState,
    SectionTemplate,
    WritingOutline,
    WritingSession,
    WritingSessionStatus,
)
from backend.research_writing.outline import OutlineArchitect
from backend.research_writing.router import create_writing_router
from backend.research_writing.store import WritingSessionRepository


@pytest.fixture()
def mock_writing_repo():
    return MagicMock(spec=WritingSessionRepository)


@pytest.fixture()
def mock_ideation_repo():
    return MagicMock()


@pytest.fixture()
def mock_agent():
    agent = MagicMock(spec=OutlineArchitect)
    agent.select_template = AsyncMock()
    agent.generate_outline = AsyncMock()
    return agent


@pytest.fixture()
def client(mock_writing_repo, mock_ideation_repo, mock_agent):
    app = FastAPI()
    app.include_router(
        create_writing_router(
            lambda: mock_writing_repo,
            lambda: mock_ideation_repo,
            lambda: mock_agent,
        )
    )
    return TestClient(app)


def _make_template() -> PaperTemplate:
    return PaperTemplate(
        id="imrad",
        name="IMRaD",
        description="标准实验论文",
        sections=(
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
        ),
    )


def _make_session(
    *,
    status: WritingSessionStatus = WritingSessionStatus.DRAFTING,
    outline: Optional[WritingOutline] = None,
    sections: Tuple[SectionState, ...] = (),
) -> WritingSession:
    return WritingSession(
        id=uuid.uuid4(),
        workspace_id=None,
        workspace_path="/tmp/ws",
        ideation_session_id=str(uuid.uuid4()),
        passport_dir="/tmp/ws/.sage/passport",
        template_id="imrad",
        title="测试论文",
        status=status,
        outline=outline,
        sections=sections,
        created_at=datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc),  # noqa: UP017
        updated_at=datetime(2026, 12, 1, 8, 0, 0, tzinfo=timezone.utc),  # noqa: UP017
    )


def test_list_templates(client):
    response = client.get("/api/v1/research-writing/templates")
    assert response.status_code == 200
    data = response.json()
    ids = [t["id"] for t in data]
    assert "imrad" in ids
    assert len(data) >= 4


def test_get_session_not_found(client, mock_writing_repo):
    mock_writing_repo.get.return_value = None
    response = client.get(f"/api/v1/research-writing/sessions/{uuid.uuid4()}")
    assert response.status_code == 404


def test_get_session_success(client, mock_writing_repo):
    session = _make_session()
    mock_writing_repo.get.return_value = session
    response = client.get(f"/api/v1/research-writing/sessions/{session.id}")
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(session.id)
    assert data["status"] == "drafting"


def test_confirm_outline_no_outline(client, mock_writing_repo):
    session = _make_session(status=WritingSessionStatus.DRAFTING, outline=None)
    mock_writing_repo.get.return_value = session
    response = client.post(
        f"/api/v1/research-writing/sessions/{session.id}/outline/confirm",
        json={},
    )
    assert response.status_code == 409


def test_confirm_outline_success(client, mock_writing_repo):
    outline = WritingOutline(
        title="大纲",
        sections=(
            SectionPlan(id="s1", title="S1", summary="", source_keys=(), order=0),
        ),
    )
    session = _make_session(
        status=WritingSessionStatus.OUTLINED, outline=outline
    )
    updated_session = WritingSession(
        id=session.id,
        workspace_id=session.workspace_id,
        workspace_path=session.workspace_path,
        ideation_session_id=session.ideation_session_id,
        passport_dir=session.passport_dir,
        template_id=session.template_id,
        title="新标题",
        status=WritingSessionStatus.WRITING,
        outline=session.outline,
        sections=session.sections,
        created_at=session.created_at,
        updated_at=session.updated_at,
    )
    mock_writing_repo.get.side_effect = [session, updated_session]
    response = client.post(
        f"/api/v1/research-writing/sessions/{session.id}/outline/confirm",
        json={"title": "新标题"},
    )
    assert response.status_code == 200
    mock_writing_repo.update_session.assert_called_once()


def test_confirm_outline_wrong_status(client, mock_writing_repo):
    session = _make_session(status=WritingSessionStatus.DRAFTING)
    session_with_outline = WritingSession(
        id=session.id,
        workspace_id=session.workspace_id,
        workspace_path=session.workspace_path,
        ideation_session_id=session.ideation_session_id,
        passport_dir=session.passport_dir,
        template_id=session.template_id,
        title=session.title,
        status=WritingSessionStatus.DRAFTING,
        outline=WritingOutline(
            title="大纲",
            sections=(
                SectionPlan(id="s1", title="S1", summary="", source_keys=(), order=0),
            ),
        ),
        sections=session.sections,
        created_at=session.created_at,
        updated_at=session.updated_at,
    )
    mock_writing_repo.get.return_value = session_with_outline
    response = client.post(
        f"/api/v1/research-writing/sessions/{session.id}/outline/confirm",
        json={},
    )
    assert response.status_code == 409
