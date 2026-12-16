"""P2-T：任务板 board / auto-resume API 测试。"""

from __future__ import annotations

import json
import time

import pytest

pytestmark = pytest.mark.unit


def _init_tmp_db(tmp_path, monkeypatch):
    from backend.data import database as db_mod

    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "board.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()


def _seed_run(
    run_id: str,
    statuses: list,
    *,
    run_status: str = "interrupted",
    resume_attempts: int = 0,
):
    from backend.data.orch_run_repo import OrchRun, OrchRunRepository
    from backend.data.orch_task_repo import OrchTaskRepository

    plan_tasks = [
        {"task_id": f"t{i + 1}", "goal": f"目标{i + 1}", "agent_id": "primary"}
        for i in range(len(statuses))
    ]
    OrchRunRepository().upsert(
        OrchRun(
            run_id=run_id,
            session_id="sess-board",
            status=run_status,
            created_at=int(time.time() * 1000),
            plan_json=json.dumps({"tasks": plan_tasks}, ensure_ascii=False),
            original_request="做一个任务",
        )
    )
    repo = OrchTaskRepository()
    for i, status in enumerate(statuses):
        repo.upsert_state(
            run_id=run_id,
            task_id=f"t{i + 1}",
            agent_id="primary",
            goal=f"目标{i + 1}",
            status=status,
            output_preview=("结果预览" + str(i + 1)) if status == "done" else None,
        )
    if resume_attempts:
        conn = repo.db.get_connection()
        conn.execute(
            "UPDATE orch_tasks SET resume_attempts = ? WHERE run_id = ?",
            (resume_attempts, run_id),
        )
        conn.commit()
    return repo


@pytest.mark.asyncio()
async def test_board_endpoint_returns_snapshot(tmp_path, monkeypatch):
    from httpx import ASGITransport

    from backend.main import app
    from backend.orchestration.task_board import TaskBoard

    _init_tmp_db(tmp_path, monkeypatch)
    repo = _seed_run("orch-board-1", ["done", "failed", "pending"], resume_attempts=1)
    board = TaskBoard(repo=repo)
    assert board.claim("orch-board-1", "t3", "dispatcher:orch-board-1:1")

    async with __import__("httpx").AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/v1/orch/runs/orch-board-1/board")

    assert resp.status_code == 200
    data = resp.json()
    assert data["run_id"] == "orch-board-1"
    assert data["run_status"] == "interrupted"
    assert data["max_resume_attempts"] >= 0
    assert "未知" in data["resume_prompt"]
    assert data["counts"]["total"] == 3
    assert data["counts"]["done"] == 1
    assert data["counts"]["failed"] == 1
    assert data["counts"]["pending"] == 1
    assert data["counts"]["active_claims"] == 1
    # t1 done / t2 failed / t3 pending，resume_attempts 均为 1 → done 不计
    assert data["counts"]["resume_pending"] == 2
    by_id = {t["task_id"]: t for t in data["tasks"]}
    assert by_id["t3"]["claim_owner"] == "dispatcher:orch-board-1:1"
    assert by_id["t2"]["resume_attempts"] == 1

    async with __import__("httpx").AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        detail = await client.get("/api/v1/orch/runs/orch-board-1")
    assert detail.status_code == 200
    detail_tasks = {t["task_id"]: t for t in detail.json()["tasks"]}
    assert detail_tasks["t2"]["resume_attempts"] == 1
    assert detail_tasks["t3"]["claim_owner"] == "dispatcher:orch-board-1:1"


@pytest.mark.asyncio()
async def test_board_endpoint_404_unknown_run(tmp_path, monkeypatch):
    from httpx import ASGITransport

    from backend.main import app

    _init_tmp_db(tmp_path, monkeypatch)
    async with __import__("httpx").AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/v1/orch/runs/orch-nope/board")
    assert resp.status_code == 404


@pytest.mark.asyncio()
async def test_auto_resume_endpoint_returns_plan_override(tmp_path, monkeypatch):
    from httpx import ASGITransport

    from backend.main import app

    _init_tmp_db(tmp_path, monkeypatch)
    _seed_run(
        "orch-auto-1",
        ["done", "pending"],
        run_status="interrupted",
        resume_attempts=1,
    )

    async with __import__("httpx").AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post("/api/v1/orch/runs/orch-auto-1/auto-resume")

    assert resp.status_code == 200
    data = resp.json()
    assert data["auto_resume"] is True
    assert data["session_id"] == "sess-board"
    override = data["plan_override"]
    assert override[0]["preset_output"] == "结果预览1"
    assert "preset_output" not in override[1]


@pytest.mark.asyncio()
async def test_auto_resume_409_without_resume_attempts(tmp_path, monkeypatch):
    from httpx import ASGITransport

    from backend.main import app

    _init_tmp_db(tmp_path, monkeypatch)
    _seed_run("orch-auto-2", ["done", "failed"], run_status="interrupted")

    async with __import__("httpx").AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.post("/api/v1/orch/runs/orch-auto-2/auto-resume")
    assert resp.status_code == 409
    assert "auto-resume" in resp.json()["detail"]


@pytest.mark.asyncio()
async def test_auto_resume_409_when_run_running_and_404_unknown(tmp_path, monkeypatch):
    from httpx import ASGITransport

    from backend.main import app

    _init_tmp_db(tmp_path, monkeypatch)
    _seed_run(
        "orch-auto-3",
        ["pending"],
        run_status="running",
        resume_attempts=1,
    )
    async with __import__("httpx").AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        running = await client.post("/api/v1/orch/runs/orch-auto-3/auto-resume")
        unknown = await client.post("/api/v1/orch/runs/orch-nope/auto-resume")
    assert running.status_code == 409
    assert "still running" in running.json()["detail"]
    assert unknown.status_code == 404
