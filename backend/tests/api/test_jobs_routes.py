"""Jobs 路由（GET /jobs, POST /jobs/{id}/cancel）测试。"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import jobs_router as jobs_router_mod


@pytest.fixture()
def registry() -> MagicMock:
    return MagicMock()


@pytest.fixture()
def client(registry: MagicMock, monkeypatch) -> TestClient:
    monkeypatch.setattr(jobs_router_mod, "get_job_registry", lambda: registry)
    app = FastAPI()
    app.include_router(jobs_router_mod.router, prefix="/api/v1")
    return TestClient(app)


def test_list_jobs_returns_snapshots(client: TestClient, registry: MagicMock) -> None:
    snapshot = MagicMock()
    snapshot.to_dict.return_value = {
        "job_id": "job-1",
        "kind": "agent",
        "label": "调研",
        "owner_session_id": "s1",
        "status": "running",
        "started_at": "2026-12-05T10:00:00+00:00",
        "elapsed_ms": 100,
        "result_summary": None,
    }
    registry.list_jobs.return_value = [snapshot]

    resp = client.get("/api/v1/jobs", params={"owner": "s1"})

    assert resp.status_code == 200
    assert resp.json() == {"jobs": [snapshot.to_dict.return_value]}
    registry.list_jobs.assert_called_once_with("s1")


def test_cancel_job_success(client: TestClient, registry: MagicMock) -> None:
    registry.cancel.return_value = True

    resp = client.post("/api/v1/jobs/job-1/cancel")

    assert resp.status_code == 200
    assert resp.json() == {"cancelled": True}
    registry.cancel.assert_called_once_with("job-1")


def test_cancel_missing_job_is_404(client: TestClient, registry: MagicMock) -> None:
    registry.cancel.return_value = False

    resp = client.post("/api/v1/jobs/job-missing/cancel")

    assert resp.status_code == 404
