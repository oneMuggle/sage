"""P2-T：持久化协作任务板 TaskBoard + write-ahead claim + 有界续跑单元测试。"""

from __future__ import annotations

import time

import pytest

from backend.data.orch_run_repo import OrchRun, OrchRunRepository
from backend.data.orch_task_repo import OrchTaskRepository
from backend.orchestration.task_board import (
    DEFAULT_MAX_RESUME_ATTEMPTS,
    RESUME_PROMPT,
    TaskBoard,
    max_resume_attempts,
)

pytestmark = pytest.mark.unit


def _seed_task(
    run_id: str = "run-board-1",
    task_id: str = "t1",
    status: str = "running",
    *,
    resume_attempts: int = 0,
):
    if OrchRunRepository().get(run_id) is None:
        OrchRunRepository().upsert(
            OrchRun(
                run_id=run_id,
                session_id="sess-board",
                status="running",
                created_at=int(time.time() * 1000),
                plan_json='{"tasks": []}',
            )
        )
    task = OrchTaskRepository()
    task.upsert_state(
        task_id=task_id,
        run_id=run_id,
        agent_id="researcher",
        goal="goal",
        status=status,
    )
    if resume_attempts:
        conn = task.db.get_connection()
        conn.execute(
            "UPDATE orch_tasks SET resume_attempts = ? WHERE run_id = ? AND task_id = ?",
            (resume_attempts, run_id, task_id),
        )
        conn.commit()
    return task


def test_claim_writes_owner_and_blocks_other_owner():
    task = _seed_task()
    board = TaskBoard(repo=task)
    assert board.claim("run-board-1", "t1", "owner-a", now_ms=1000, lease_ms=500) is True
    row = task.get("run-board-1", "t1")
    assert row.claim_owner == "owner-a"
    assert row.claimed_at == 1000
    assert row.claim_expires_at == 1500

    # 其他执行者拿不到活跃 claim
    assert board.claim("run-board-1", "t1", "owner-b", now_ms=1100, lease_ms=500) is False
    # 同一 owner 重入是幂等的
    assert board.claim("run-board-1", "t1", "owner-a", now_ms=1200, lease_ms=500) is True
    assert task.get("run-board-1", "t1").claim_owner == "owner-a"


def test_expired_claim_can_be_reclaimed():
    task = _seed_task()
    board = TaskBoard(repo=task)
    assert board.claim("run-board-1", "t1", "owner-a", now_ms=1000, lease_ms=100) is True
    # 租约未过期 → 拒绝
    assert board.claim("run-board-1", "t1", "owner-b", now_ms=1050, lease_ms=100) is False
    # 租约过期 → 可被抢占
    assert board.claim("run-board-1", "t1", "owner-b", now_ms=1200, lease_ms=100) is True
    assert task.get("run-board-1", "t1").claim_owner == "owner-b"


def test_release_claim_only_by_owner():
    task = _seed_task()
    board = TaskBoard(repo=task)
    assert board.claim("run-board-1", "t1", "owner-a", now_ms=1000) is True
    assert board.release("run-board-1", "t1", owner="owner-b") is False
    assert task.get("run-board-1", "t1").claim_owner == "owner-a"
    assert board.release("run-board-1", "t1", owner="owner-a") is True
    row = task.get("run-board-1", "t1")
    assert row.claim_owner is None
    assert row.claimed_at is None
    assert row.claim_expires_at is None


def test_claim_returns_true_when_task_row_missing():
    """任务行尚未落库（部分旧测试/降级场景）→ fail-open 不阻断执行。"""
    task = OrchTaskRepository()
    board = TaskBoard(repo=task)
    assert board.claim("run-missing", "no-such-task", "owner-a") is True


def test_claim_rejected_for_done_task():
    task = _seed_task(status="done")
    board = TaskBoard(repo=task)
    assert board.claim("run-board-1", "t1", "owner-a") is False
    assert task.get("run-board-1", "t1").claim_owner is None


def test_try_claim_auto_resume_increments_attempts_write_ahead():
    task = _seed_task(status="failed")
    board = TaskBoard(repo=task)
    assert board.try_claim_auto_resume(
        "run-board-1", "t1", owner="recovery", max_attempts=2, now_ms=1000, lease_ms=500
    ) == 1
    row = task.get("run-board-1", "t1")
    assert row.resume_attempts == 1
    assert row.status == "pending"
    assert row.error is None
    assert row.claim_owner == "recovery"

    # 释放后再次崩溃再次授予 → attempts 递增到 2
    assert board.release("run-board-1", "t1", owner="recovery") is True
    assert board.try_claim_auto_resume(
        "run-board-1", "t1", owner="recovery", max_attempts=2, now_ms=2000, lease_ms=500
    ) == 2
    assert board.release("run-board-1", "t1", owner="recovery") is True
    # 达到上限 → 拒绝
    assert (
        board.try_claim_auto_resume(
            "run-board-1", "t1", owner="recovery", max_attempts=2, now_ms=3000
        )
        is None
    )
    assert task.get("run-board-1", "t1").resume_attempts == 2


def test_try_claim_auto_resume_force_steals_live_claim_but_cas_respects_it():
    task = _seed_task(status="running")
    board = TaskBoard(repo=task)
    assert board.claim("run-board-1", "t1", "dead-process", now_ms=1000, lease_ms=10_000)
    # 非 force：活跃 claim 阻止（并发恢复双跑防护）
    assert (
        board.try_claim_auto_resume(
            "run-board-1", "t1", owner="recovery", max_attempts=2, now_ms=2000
        )
        is None
    )
    # force（启动期 leader 对账，孤儿 lane 属已死执行者）→ 抢占并记账
    assert (
        board.try_claim_auto_resume(
            "run-board-1", "t1", owner="recovery", max_attempts=2, now_ms=2000, force=True
        )
        == 1
    )
    row = task.get("run-board-1", "t1")
    assert row.claim_owner == "recovery"
    assert row.status == "pending"


def test_try_claim_auto_resume_skips_done_task():
    task = _seed_task(status="done", resume_attempts=1)
    board = TaskBoard(repo=task)
    assert (
        board.try_claim_auto_resume(
            "run-board-1", "t1", owner="recovery", max_attempts=5, force=True
        )
        is None
    )
    row = task.get("run-board-1", "t1")
    assert row.status == "done"
    assert row.resume_attempts == 1


def test_snapshot_counts_and_fields():
    task = _seed_task(task_id="t1", status="done")
    _seed_task(task_id="t2", status="failed", resume_attempts=1)
    _seed_task(task_id="t3", status="pending")
    board = TaskBoard(repo=task)
    assert board.claim("run-board-1", "t3", "owner-a", now_ms=int(time.time() * 1000))
    snap = board.snapshot("run-board-1")
    assert snap["run_id"] == "run-board-1"
    assert snap["max_resume_attempts"] == DEFAULT_MAX_RESUME_ATTEMPTS
    assert snap["resume_prompt"] == RESUME_PROMPT
    assert snap["counts"]["total"] == 3
    assert snap["counts"]["done"] == 1
    assert snap["counts"]["failed"] == 1
    assert snap["counts"]["pending"] == 1
    assert snap["counts"]["active_claims"] == 1
    assert snap["counts"]["resume_pending"] == 1
    assert snap["counts"]["resume_attempts_total"] == 1
    by_id = {t["task_id"]: t for t in snap["tasks"]}
    assert by_id["t3"]["claim_owner"] == "owner-a"
    assert by_id["t2"]["resume_attempts"] == 1


def test_max_resume_attempts_env(monkeypatch):
    monkeypatch.delenv("SAGE_ORCH_MAX_RESUME_ATTEMPTS", raising=False)
    assert max_resume_attempts() == DEFAULT_MAX_RESUME_ATTEMPTS
    monkeypatch.setenv("SAGE_ORCH_MAX_RESUME_ATTEMPTS", "3")
    assert max_resume_attempts() == 3
    monkeypatch.setenv("SAGE_ORCH_MAX_RESUME_ATTEMPTS", "0")
    assert max_resume_attempts() == 0
    monkeypatch.setenv("SAGE_ORCH_MAX_RESUME_ATTEMPTS", "bogus")
    assert max_resume_attempts() == DEFAULT_MAX_RESUME_ATTEMPTS
    monkeypatch.setenv("SAGE_ORCH_MAX_RESUME_ATTEMPTS", "-1")
    assert max_resume_attempts() == DEFAULT_MAX_RESUME_ATTEMPTS
