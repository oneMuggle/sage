"""research_project 护照显式绑定与写作会话优先绑定测试。"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.data.database import Database
from backend.literature.passport import export_passport
from backend.literature.run_store import create_run
from backend.research_project.models import (
    OutputType,
    ResearchPhase,
    ResearchProject,
)
from backend.research_project.router import create_research_router
from backend.research_project.store import ResearchProjectRepository

pytestmark = pytest.mark.unit

BASE = "/api/v1/research-projects"


@pytest.fixture()
def repo(tmp_path: Path) -> ResearchProjectRepository:
    database = Database(str(tmp_path / "projects.db"))
    database.init_db()
    repository = ResearchProjectRepository(database)
    repository.ensure_schema()
    return repository


@pytest.fixture()
def client(repo: ResearchProjectRepository) -> TestClient:
    app = FastAPI()
    app.include_router(create_research_router(lambda: repo))
    return TestClient(app)


def _new_project(repo: ResearchProjectRepository) -> ResearchProject:
    project = ResearchProject(
        id=uuid.uuid4(),
        title="示例项目",
        output_type=OutputType.PAPER,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=(),
    )
    repo.create(project)
    return project


def _make_passport(workspace: Path, run_id: str) -> str:
    run_root = workspace / ".sage" / "literature_runs"
    run_root.mkdir(parents=True, exist_ok=True)
    run = create_run(run_root, topic="LLM 幻觉检测", site_id="test-site", run_id=run_id)
    manifest = export_passport(run, make_zip=False)
    return manifest["paths"]["dir"]


def test_bind_and_get_passport(client, repo, tmp_path):
    project = _new_project(repo)
    passport_dir = _make_passport(tmp_path, "run-1")

    resp = client.post(
        f"{BASE}/{project.id}/passport",
        json={"workspace_path": str(tmp_path), "run_id": "run-1"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["passport_dir"] == passport_dir
    assert data["run_id"] == "run-1"
    assert data["manifest_sha256"]

    fetched = client.get(f"{BASE}/{project.id}/passport").json()
    assert fetched["passport_dir"] == passport_dir
    assert fetched["run_id"] == "run-1"


def test_bind_missing_run_returns_400(client, repo, tmp_path):
    project = _new_project(repo)
    resp = client.post(
        f"{BASE}/{project.id}/passport",
        json={"workspace_path": str(tmp_path), "run_id": "run-missing"},
    )
    assert resp.status_code == 400


def test_bind_rejects_invalid_run_id(client, repo, tmp_path):
    project = _new_project(repo)
    resp = client.post(
        f"{BASE}/{project.id}/passport",
        json={"workspace_path": str(tmp_path), "run_id": "../etc"},
    )
    assert resp.status_code == 400


def test_bind_rejects_tampered_passport(client, repo, tmp_path):
    project = _new_project(repo)
    passport_dir = Path(_make_passport(tmp_path, "run-1"))
    readme = passport_dir / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8") + "\n篡改", encoding="utf-8")

    resp = client.post(
        f"{BASE}/{project.id}/passport",
        json={"workspace_path": str(tmp_path), "run_id": "run-1"},
    )
    assert resp.status_code == 422


def test_writing_session_prefers_bound_passport(client, repo, tmp_path):
    project = _new_project(repo)
    bound_dir = _make_passport(tmp_path, "run-1")
    resp = client.post(
        f"{BASE}/{project.id}/passport",
        json={"workspace_path": str(tmp_path), "run_id": "run-1"},
    )
    assert resp.status_code == 200, resp.text

    # 造一个 mtime 更新的 run-2 护照；绑定会话应仍使用显式绑定的 run-1。
    _make_passport(tmp_path, "run-2")

    resp = client.post(
        f"{BASE}/{project.id}/writing-session",
        json={"workspace_path": str(tmp_path)},
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["passport_dir"] == bound_dir
    assert data["passport_source"] == "bound"


def test_writing_session_legacy_fallback_persists_binding(client, repo, tmp_path):
    project = _new_project(repo)
    passport_dir = _make_passport(tmp_path, "run-1")

    resp = client.post(
        f"{BASE}/{project.id}/writing-session",
        json={"workspace_path": str(tmp_path)},
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["passport_dir"] == passport_dir
    assert data["passport_source"] == "mtime_fallback"

    # legacy 回退结果落库：再次 GET 可见绑定。
    fetched = client.get(f"{BASE}/{project.id}/passport").json()
    assert fetched["passport_dir"] == passport_dir
