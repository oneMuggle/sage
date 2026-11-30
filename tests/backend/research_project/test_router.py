import uuid
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.research_project.router import create_research_router
from backend.research_project.store import ResearchProjectRepository


@pytest.fixture
def mock_repo():
    return MagicMock(spec=ResearchProjectRepository)


@pytest.fixture
def client(mock_repo):
    app = FastAPI()
    app.include_router(create_research_router(lambda: mock_repo))
    return TestClient(app)


def test_create_project(client, mock_repo):
    from backend.research_project.models import OutputType, ResearchPhase, ResearchProject

    mock_repo.create.return_value = None
    mock_repo.get.return_value = ResearchProject(
        id=uuid.uuid4(),
        title="新项目",
        output_type=OutputType.PAPER,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=(),
    )
    response = client.post(
        "/api/v1/research-projects",
        json={"title": "新项目", "output_type": "paper"},
    )
    assert response.status_code == 201
    data = response.json()
    assert data["title"] == "新项目"


def test_list_projects(client, mock_repo):
    mock_repo.list_projects.return_value = []
    response = client.get("/api/v1/research-projects")
    assert response.status_code == 200
    assert response.json() == []


def test_get_project_not_found(client, mock_repo):
    mock_repo.get.return_value = None
    response = client.get(f"/api/v1/research-projects/{uuid.uuid4()}")
    assert response.status_code == 404


def test_advance_phase_success(client, mock_repo):
    from datetime import datetime, timezone

    from backend.research_project.models import (
        OutputType,
        PhaseRecord,
        PhaseStatus,
        ResearchPhase,
        ResearchProject,
    )

    mock_repo.get.return_value = ResearchProject(
        id=uuid.uuid4(),
        title="阶段推进测试",
        output_type=OutputType.PAPER,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=(
            PhaseRecord(
                phase=ResearchPhase.TOPIC_SELECTION,
                status=PhaseStatus.COMPLETED,
                entered_at=datetime.now(timezone.utc),
                completed_at=datetime.now(timezone.utc),
                artifacts=(),
            ),
        ),
    )
    response = client.post(
        f"/api/v1/research-projects/{uuid.uuid4()}/advance-phase",
        json={"target_phase": "literature_review"},
    )
    assert response.status_code == 200
    mock_repo.advance_phase.assert_called_once()
