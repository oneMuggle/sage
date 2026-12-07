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


def test_list_jobs_stalled_filter(client: TestClient, registry: MagicMock) -> None:
    stuck = MagicMock()
    stuck.stalled = True
    stuck.to_dict.return_value = {"job_id": "job-stuck"}
    healthy = MagicMock()
    healthy.stalled = False
    registry.list_jobs.return_value = [stuck, healthy]

    resp = client.get("/api/v1/jobs", params={"stalled": "true"})

    assert resp.status_code == 200
    assert resp.json() == {"jobs": [{"job_id": "job-stuck"}]}
    registry.list_jobs.assert_called_once_with(None)


def test_job_output_success(client: TestClient, registry: MagicMock) -> None:
    snapshot = MagicMock()
    snapshot.status.value = "running"
    snapshot.output_offset = 0
    snapshot.output_lossy = False
    registry.get.return_value = snapshot
    registry.output_tail.return_value = ["[start] 调研", "step 2"]

    resp = client.get("/api/v1/jobs/job-1/output", params={"lines": 2})

    assert resp.status_code == 200
    assert resp.json() == {
        "job_id": "job-1",
        "status": "running",
        "lines": ["[start] 调研", "step 2"],
        "next_offset": 0,
        "lossy": False,
        "eof": True,
    }
    registry.output_tail.assert_called_once_with("job-1", 2)


def test_job_output_offset_reads_incrementally(
    client: TestClient, registry: MagicMock
) -> None:
    snapshot = MagicMock()
    snapshot.status.value = "running"
    registry.get.return_value = snapshot
    registry.read_output.return_value = {
        "lines": ["step 2"],
        "next_offset": 42,
        "lossy": False,
        "eof": False,
    }

    resp = client.get(
        "/api/v1/jobs/job-1/output", params={"offset": 20, "max_bytes": 64}
    )

    assert resp.status_code == 200
    assert resp.json() == {
        "job_id": "job-1",
        "status": "running",
        "lines": ["step 2"],
        "next_offset": 42,
        "lossy": False,
        "eof": False,
    }
    registry.read_output.assert_called_once_with("job-1", offset=20, max_bytes=64)


def test_job_output_missing_is_404(client: TestClient, registry: MagicMock) -> None:
    registry.get.return_value = None

    resp = client.get("/api/v1/jobs/job-missing/output")

    assert resp.status_code == 404
