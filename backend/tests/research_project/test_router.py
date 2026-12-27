"""研究项目 REST API 路由测试。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Tuple
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.research_project.models import (
    OutputType,
    PhaseRecord,
    PhaseStatus,
    ResearchPhase,
    ResearchProject,
)
from backend.research_project.router import create_research_router
from backend.research_project.store import ResearchProjectRepository


@pytest.fixture()
def mock_repo():
    return MagicMock(spec=ResearchProjectRepository)


@pytest.fixture()
def client(mock_repo):
    app = FastAPI()
    app.include_router(create_research_router(lambda: mock_repo))
    return TestClient(app)


def _project(
    *,
    title: str = "新项目",
    phase: ResearchPhase = ResearchPhase.TOPIC_SELECTION,
    phases: Tuple[PhaseRecord, ...] = (),
) -> ResearchProject:
    return ResearchProject(
        id=uuid.uuid4(),
        title=title,
        output_type=OutputType.PAPER,
        current_phase=phase,
        workspace_id=None,
        phases=phases,
    )


def test_create_project(client, mock_repo):
    mock_repo.create.return_value = None
    mock_repo.get.return_value = _project()
    response = client.post(
        "/api/v1/research-projects",
        json={"title": "新项目", "output_type": "paper"},
    )
    assert response.status_code == 201
    data = response.json()
    assert data["title"] == "新项目"
    assert data["output_type"] == "paper"
    assert data["current_phase"] == "topic_selection"
    mock_repo.create.assert_called_once()


def test_create_project_invalid_output_type_returns_400(client, mock_repo):
    response = client.post(
        "/api/v1/research-projects",
        json={"title": "坏类型", "output_type": "not-a-type"},
    )
    assert response.status_code == 400
    mock_repo.create.assert_not_called()


def test_list_projects(client, mock_repo):
    mock_repo.list_projects.return_value = []
    response = client.get("/api/v1/research-projects")
    assert response.status_code == 200
    assert response.json() == []
    mock_repo.list_projects.assert_called_once()


def test_list_projects_serializes(client, mock_repo):
    mock_repo.list_projects.return_value = [_project(title="已有项目")]
    response = client.get("/api/v1/research-projects")
    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 1
    assert payload[0]["title"] == "已有项目"


def test_get_project_not_found(client, mock_repo):
    mock_repo.get.return_value = None
    response = client.get(f"/api/v1/research-projects/{uuid.uuid4()}")
    assert response.status_code == 404


def test_get_project_success(client, mock_repo):
    mock_repo.get.return_value = _project(title="详情项目")
    response = client.get(f"/api/v1/research-projects/{uuid.uuid4()}")
    assert response.status_code == 200
    assert response.json()["title"] == "详情项目"


def test_get_project_not_found_advance(client, mock_repo):
    mock_repo.get.return_value = None
    response = client.post(
        f"/api/v1/research-projects/{uuid.uuid4()}/advance-phase",
        json={"target_phase": "literature_review"},
    )
    assert response.status_code == 404


def test_advance_phase_success(client, mock_repo):
    mock_repo.get.return_value = _project(
        title="阶段推进测试",
        phases=(
            PhaseRecord(
                phase=ResearchPhase.TOPIC_SELECTION,
                status=PhaseStatus.COMPLETED,
                entered_at=datetime.now(timezone.utc),  # noqa: UP017 — datetime.UTC 仅 Py3.11+
                completed_at=datetime.now(timezone.utc),  # noqa: UP017 — datetime.UTC 仅 Py3.11+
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
    assert mock_repo.update_phase.call_count == 2


def test_advance_phase_invalid_transition_returns_400(client, mock_repo):
    mock_repo.get.return_value = _project()
    response = client.post(
        f"/api/v1/research-projects/{uuid.uuid4()}/advance-phase",
        json={"target_phase": "output"},
    )
    assert response.status_code == 400
    mock_repo.advance_phase.assert_not_called()


def test_advance_phase_unknown_phase_returns_400(client, mock_repo):
    mock_repo.get.return_value = _project()
    response = client.post(
        f"/api/v1/research-projects/{uuid.uuid4()}/advance-phase",
        json={"target_phase": "not-a-phase"},
    )
    assert response.status_code == 400
    mock_repo.advance_phase.assert_not_called()
