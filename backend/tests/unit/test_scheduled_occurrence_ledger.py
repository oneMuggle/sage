"""Phase 1 定时任务 occurrence（槽位）账本回归测试。

覆盖：
- 槽位仓储 begin/finish 的 CAS 与幂等（completed/skipped/unknown 拒绝重跑，
  failed 允许重试且 attempt 递增）
- misfire skip 落 ``skipped`` 账、推进 next_run、不计失败
- 同一槽位重复 fire 只执行一次；失败退避重试沿用同一 run_id
- 启动恢复：running 滞留 > cutoff 置 unknown
- prune 清理过期记录
- doctor 快照暴露 recent_occurrences / occurrence_status_counts
"""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock

import pytest

from backend.data.scheduled_occurrence_repository import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_SKIPPED,
    STATUS_UNKNOWN,
    ScheduledOccurrenceRepository,
    make_run_id,
)
from backend.domain.scheduler import MisfirePolicy, RunOutcome, ScheduledTask
from backend.services.scheduler import SchedulerService
from backend.services.task_recovery import recover_interrupted_occurrences
from backend.utils.timezones import utc_now


@pytest.fixture()
def occurrence_repo(setup_test_db) -> ScheduledOccurrenceRepository:
    return ScheduledOccurrenceRepository(setup_test_db)


@pytest.fixture()
def scheduler_service(tmp_path: Path, setup_test_db) -> SchedulerService:
    message_repo = MagicMock()
    message_repo.insert = MagicMock(return_value={"id": "msg-occ"})
    session_repo = MagicMock()
    session_repo.exists = MagicMock(return_value=True)
    svc = SchedulerService(
        store_path=tmp_path / "scheduled_tasks.json",
        message_repo=message_repo,
        session_repo=session_repo,
        db=setup_test_db,
    )
    yield svc
    svc.shutdown()


def _add_task(svc: SchedulerService, name: str = "occ test") -> ScheduledTask:
    return svc.add_task(
        name=name,
        task_type="recurring",
        schedule={"kind": "recurring", "cron": "* * * * *"},
        session_id="sess-occ",
        content="ping",
        mode="execute",
    )


# ─── 仓储 CAS ──────────────────────────────────────────────────────


class TestOccurrenceRepository:
    def test_begin_claims_and_rejects_duplicate_running(
        self, occurrence_repo: ScheduledOccurrenceRepository
    ) -> None:
        rid = make_run_id("task-a", 1000)
        row = occurrence_repo.begin("task-a", 1000, run_id=rid)

        assert row is not None
        assert row["status"] == "running"
        assert row["attempt"] == 1
        assert occurrence_repo.begin("task-a", 1000, run_id=rid) is None

    def test_completed_slot_never_reruns(
        self, occurrence_repo: ScheduledOccurrenceRepository
    ) -> None:
        rid = make_run_id("task-b", 2000)
        assert occurrence_repo.begin("task-b", 2000, run_id=rid) is not None
        occurrence_repo.finish(rid, status=STATUS_COMPLETED)

        assert occurrence_repo.begin("task-b", 2000, run_id=rid) is None
        row = occurrence_repo.get(rid)
        assert row is not None
        assert row["status"] == STATUS_COMPLETED

    def test_failed_slot_can_retry_with_attempt_increment(
        self, occurrence_repo: ScheduledOccurrenceRepository
    ) -> None:
        rid = make_run_id("task-c", 3000)
        assert occurrence_repo.begin("task-c", 3000, run_id=rid) is not None
        occurrence_repo.finish(rid, status=STATUS_FAILED, error="boom")

        retried = occurrence_repo.begin("task-c", 3000, run_id=rid)
        assert retried is not None
        assert retried["attempt"] == 2

    def test_record_terminal_blocks_rerun_and_is_idempotent(
        self, occurrence_repo: ScheduledOccurrenceRepository
    ) -> None:
        rid = make_run_id("task-d", 4000)
        occurrence_repo.record_terminal(
            "task-d", 4000, rid, STATUS_SKIPPED, error="misfire"
        )
        occurrence_repo.record_terminal(
            "task-d", 4000, rid, STATUS_SKIPPED, error="misfire again"
        )

        assert occurrence_repo.begin("task-d", 4000, run_id=rid) is None
        row = occurrence_repo.get(rid)
        assert row is not None
        assert row["status"] == STATUS_SKIPPED

    def test_fail_stale_running_marks_unknown(
        self, occurrence_repo: ScheduledOccurrenceRepository, setup_test_db
    ) -> None:
        rid = make_run_id("task-e", 5000)
        assert occurrence_repo.begin("task-e", 5000, run_id=rid) is not None
        old = (utc_now() - timedelta(hours=1)).isoformat()
        conn = setup_test_db.get_connection()
        conn.execute(
            "UPDATE scheduled_occurrences SET updated_at = ? WHERE run_id = ?",
            (old, rid),
        )
        conn.commit()

        recovered = recover_interrupted_occurrences(
            occurrence_repo=occurrence_repo, cutoff_seconds=900
        )

        assert recovered == 1
        row = occurrence_repo.get(rid)
        assert row is not None
        assert row["status"] == STATUS_UNKNOWN
        assert occurrence_repo.begin("task-e", 5000, run_id=rid) is None

    def test_prune_removes_old_terminal_records(
        self, occurrence_repo: ScheduledOccurrenceRepository
    ) -> None:
        old_rid = make_run_id("task-f", 6000)
        new_rid = make_run_id("task-f", 7000)
        occurrence_repo.record_terminal("task-f", 6000, old_rid, STATUS_SKIPPED)
        occurrence_repo.record_terminal("task-f", 7000, new_rid, STATUS_SKIPPED)
        old_ts = (utc_now() - timedelta(days=40)).isoformat()
        conn = occurrence_repo.db.get_connection()
        conn.execute(
            "UPDATE scheduled_occurrences SET finished_at = ?, updated_at = ? "
            "WHERE run_id = ?",
            (old_ts, old_ts, old_rid),
        )
        conn.commit()

        removed = occurrence_repo.prune(
            (utc_now() - timedelta(days=30)).isoformat()
        )

        assert removed == 1
        assert occurrence_repo.get(old_rid) is None
        assert occurrence_repo.get(new_rid) is not None


# ─── 调度器接线 ─────────────────────────────────────────────────────


class TestSchedulerOccurrenceWiring:
    def test_duplicate_fire_of_same_slot_executes_once(
        self, scheduler_service: SchedulerService
    ) -> None:
        task = _add_task(scheduler_service)
        executor = MagicMock(
            return_value=RunOutcome(
                status="succeeded", message_id="m-1", duration_ms=5
            )
        )
        scheduler_service.set_executor(executor)
        slot = int(time.time() * 1000)
        rid = make_run_id(task.id, slot)

        scheduler_service._fire(task, occurrence_run_id=rid, scheduled_at=slot)
        scheduler_service._fire(task, occurrence_run_id=rid, scheduled_at=slot)

        assert executor.call_count == 1
        row = scheduler_service._occurrence_repository.get(rid)
        assert row is not None
        assert row["status"] == STATUS_COMPLETED

    def test_failure_retry_reuses_same_slot_and_counts_attempts(
        self, scheduler_service: SchedulerService
    ) -> None:
        task = _add_task(scheduler_service)
        slot = int(time.time() * 1000)
        rid = make_run_id(task.id, slot)

        fail_runner = MagicMock(
            return_value=RunOutcome(status="failed", error="boom", duration_ms=5)
        )
        scheduler_service.set_executor(fail_runner)
        scheduler_service._fire(task, occurrence_run_id=rid, scheduled_at=slot)

        updated = scheduler_service._tasks[task.id]
        assert updated.pending_occurrence_run_id == rid
        assert updated.pending_occurrence_scheduled_at == slot
        row = scheduler_service._occurrence_repository.get(rid)
        assert row is not None
        assert row["status"] == STATUS_FAILED
        assert row["attempt"] == 1

        ok_runner = MagicMock(
            return_value=RunOutcome(
                status="succeeded", message_id="m-2", duration_ms=5
            )
        )
        scheduler_service.set_executor(ok_runner)
        # pending 槽位优先：即使 next_run 已被改写成退避时间，槽位仍不变
        scheduler_service._fire_scheduled(updated)

        row = scheduler_service._occurrence_repository.get(rid)
        assert row is not None
        assert row["status"] == STATUS_COMPLETED
        assert row["attempt"] == 2
        assert scheduler_service._tasks[task.id].pending_occurrence_run_id is None

    def test_misfire_skip_records_slot_without_counting_failure(
        self, scheduler_service: SchedulerService
    ) -> None:
        scheduler_service._misfire_policy = MisfirePolicy(
            grace_ms=1000, on_miss="skip"
        )
        task = _add_task(scheduler_service)
        past_ms = int(time.time() * 1000) - 60_000
        task = replace(task, next_run=past_ms)
        scheduler_service._tasks[task.id] = task
        executor = MagicMock()
        scheduler_service.set_executor(executor)

        scheduler_service._fire_scheduled(task)

        executor.assert_not_called()
        updated = scheduler_service._tasks[task.id]
        assert updated.last_status == "missed"
        assert "misfire" in (updated.last_error or "")
        assert task.id not in scheduler_service._consecutive_failures
        row = scheduler_service._occurrence_repository.get(
            make_run_id(task.id, past_ms)
        )
        assert row is not None
        assert row["status"] == STATUS_SKIPPED
        assert updated.next_run is not None
        assert updated.next_run > past_ms

    def test_doctor_snapshot_exposes_occurrences(
        self, scheduler_service: SchedulerService
    ) -> None:
        task = _add_task(scheduler_service)
        executor = MagicMock(
            return_value=RunOutcome(
                status="succeeded", message_id="m-3", duration_ms=5
            )
        )
        scheduler_service.set_executor(executor)
        slot = int(time.time() * 1000)
        scheduler_service._fire(
            task, occurrence_run_id=make_run_id(task.id, slot), scheduled_at=slot
        )

        snapshot: Dict[str, Any] = scheduler_service.get_doctor_snapshot()

        assert snapshot["recent_occurrences"]
        assert snapshot["occurrence_status_counts"].get(STATUS_COMPLETED, 0) >= 1
