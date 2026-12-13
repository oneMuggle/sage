"""批次 1A：定时任务可靠性回归测试。

覆盖 v36 行为：
- leader 周期性同步 follower 的增/删/改（S1）；
- per-task misfire 覆盖与启动期漏槽折叠（S2/S3）；
- 一次性任务停机错过记为 missed 并写 occurrence（S2）；
- 手动触发使用独立台账，不推进 next_run/run_count（S5）；
- 整点 cron 的稳定抖动（S3）；
- 跨实例编辑保护（S1）。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Optional
from unittest.mock import MagicMock

import pytest

from backend.domain.scheduler import MisfirePolicy, RunOutcome, ScheduledTask
from backend.services.scheduler import STAGGER_WINDOW_MS, SchedulerService, ValidationError

pytestmark = pytest.mark.unit


def _service(
    db: object,
    tmp_path: Path,
    policy: Optional[MisfirePolicy] = None,
) -> SchedulerService:
    message_repo = MagicMock()
    message_repo.insert = MagicMock(return_value={"id": "msg-1"})
    session_repo = MagicMock()
    session_repo.exists = MagicMock(return_value=True)
    return SchedulerService(
        store_path=tmp_path / "scheduled_tasks.json",
        message_repo=message_repo,
        session_repo=session_repo,
        db=db,
        misfire_policy=policy,
    )


def _add(svc: SchedulerService, **overrides: object) -> ScheduledTask:
    kwargs = {
        "name": "hourly check",
        "task_type": "recurring",
        "schedule": {"kind": "recurring", "cron": "0 * * * *"},
        "session_id": "sess-rel",
        "content": "ping",
        "mode": "execute",
    }
    kwargs.update(overrides)
    return svc.add_task(**kwargs)  # type: ignore[arg-type]


def _put_raw(svc: SchedulerService, task: ScheduledTask) -> None:
    """直接注入一个手工构造的任务（模拟旧库/停机前的状态）。"""
    with svc._lock:  # noqa: SLF001 — 单元测试需要构造特定持久化态
        svc._tasks[task.id] = task  # noqa: SLF001
        svc._persist(task)  # noqa: SLF001


class TestStagger:
    def test_hourly_cron_offset_is_stable_and_within_window(
        self, setup_test_db, tmp_path: Path
    ) -> None:
        svc = _service(setup_test_db, tmp_path)
        task = _add(svc)
        raw = svc._compute_next_cron_run("0 * * * *")  # noqa: SLF001
        first = svc._compute_next_cron_run("0 * * * *", task_id=task.id)  # noqa: SLF001
        second = svc._compute_next_cron_run("0 * * * *", task_id=task.id)  # noqa: SLF001

        assert first == second
        # croniter 每次调用以 now 为基准，允许毫秒级差异。
        assert 0 <= first - raw < STAGGER_WINDOW_MS + 2_000

    def test_daily_cron_is_not_staggered(self, setup_test_db, tmp_path: Path) -> None:
        svc = _service(setup_test_db, tmp_path)
        raw = svc._compute_next_cron_run("0 9 * * *")  # noqa: SLF001
        shifted = svc._compute_next_cron_run("0 9 * * *", task_id="task-x")  # noqa: SLF001
        assert abs(shifted - raw) < 2_000


class TestMisfireOverride:
    def test_per_task_policy_wins_over_global(
        self, setup_test_db, tmp_path: Path
    ) -> None:
        svc = _service(
            setup_test_db,
            tmp_path,
            policy=MisfirePolicy(grace_ms=300_000, on_miss="skip"),
        )
        task = _add(svc, misfire_grace_ms=1_000, misfire_on_miss="expire")

        policy = svc._policy_for(task)  # noqa: SLF001
        assert policy.grace_ms == 1_000
        assert policy.on_miss == "expire"

    def test_expire_policy_disables_task(
        self, setup_test_db, tmp_path: Path
    ) -> None:
        svc = _service(setup_test_db, tmp_path)
        now_ms = int(time.time() * 1000)
        task = ScheduledTask(
            id="task-expire",
            name="expire",
            type="recurring",
            schedule={"kind": "recurring", "cron": "0 * * * *"},
            session_id="sess-rel",
            content="ping",
            enabled=True,
            created_at=now_ms,
            next_run=now_ms - 60_000,
            last_status="never",
            mode="execute",
            misfire_grace_ms=1_000,
            misfire_on_miss="expire",
        )
        _put_raw(svc, task)

        svc._fire_scheduled(task)  # noqa: SLF001

        updated = svc.get_task(task.id)
        assert updated.enabled is False
        assert updated.last_status == "expired"
        assert updated.next_run is None


class TestStartupFolding:
    def test_skip_folds_missed_slots(
        self, setup_test_db, tmp_path: Path
    ) -> None:
        svc = _service(setup_test_db, tmp_path)
        now_ms = int(time.time() * 1000)
        task = ScheduledTask(
            id="task-fold-skip",
            name="fold skip",
            type="recurring",
            schedule={"kind": "recurring", "cron": "0 * * * *"},
            session_id="sess-rel",
            content="ping",
            enabled=True,
            created_at=now_ms,
            next_run=now_ms - 3 * 3600 * 1000,
            last_status="never",
            mode="execute",
        )
        _put_raw(svc, task)

        svc._fold_missed_on_startup_all()  # noqa: SLF001

        updated = svc.get_task(task.id)
        assert updated.enabled is True
        assert updated.last_status == "missed"
        assert updated.next_run is not None
        assert updated.next_run > now_ms
        occurrences = svc.list_occurrences(task_id=task.id)
        assert occurrences
        assert occurrences[0]["status"] == "skipped"
        assert "folded" in occurrences[0]["error"]

    def test_run_late_keeps_single_catch_up(
        self, setup_test_db, tmp_path: Path
    ) -> None:
        svc = _service(setup_test_db, tmp_path)
        now_ms = int(time.time() * 1000)
        task = ScheduledTask(
            id="task-fold-late",
            name="fold late",
            type="recurring",
            schedule={"kind": "recurring", "cron": "0 * * * *"},
            session_id="sess-rel",
            content="ping",
            enabled=True,
            created_at=now_ms,
            next_run=now_ms - 3 * 3600 * 1000,
            last_status="never",
            mode="execute",
            misfire_on_miss="run_late",
        )
        _put_raw(svc, task)

        svc._fold_missed_on_startup_all()  # noqa: SLF001

        updated = svc.get_task(task.id)
        assert updated.enabled is True
        assert updated.next_run is not None
        assert updated.next_run >= now_ms - 1_000
        # 只补跑最新一次：next_run 立即（错峰窗口内），不枚举全部漏槽。
        assert updated.next_run < now_ms + 60_000

    def test_oneshot_downtime_is_missed(
        self, setup_test_db, tmp_path: Path
    ) -> None:
        svc = _service(setup_test_db, tmp_path)
        now_ms = int(time.time() * 1000)
        task = ScheduledTask(
            id="task-once-missed",
            name="once missed",
            type="once",
            schedule={"kind": "once", "at": now_ms - 60_000},
            session_id="sess-rel",
            content="ping",
            enabled=True,
            created_at=now_ms - 120_000,
            next_run=now_ms - 60_000,
            last_status="never",
            mode="execute",
        )
        _put_raw(svc, task)

        svc._record_oneshot_missed(task)  # noqa: SLF001

        updated = svc.get_task(task.id)
        assert updated.enabled is False
        assert updated.last_status == "missed"
        assert updated.next_run is None
        occurrences = svc.list_occurrences(task_id=task.id)
        assert occurrences
        assert occurrences[0]["status"] == "missed"


class TestManualRun:
    def test_manual_run_does_not_move_schedule_or_count_failures(
        self, setup_test_db, tmp_path: Path
    ) -> None:
        svc = _service(setup_test_db, tmp_path)
        task = _add(svc)
        before = svc.get_task(task.id)

        svc.set_executor(
            lambda _t: RunOutcome(status="failed", error="boom", duration_ms=5)
        )
        svc.run_now(task.id)

        after = svc.get_task(task.id)
        assert after.next_run == before.next_run
        assert after.run_count == before.run_count
        assert after.enabled == before.enabled
        assert after.last_status == "failed"
        assert svc.get_doctor_snapshot()["consecutive_failures_snapshot"] == {}

    def test_manual_run_of_disabled_task_is_allowed(
        self, setup_test_db, tmp_path: Path
    ) -> None:
        svc = _service(setup_test_db, tmp_path)
        task = _add(svc, enabled=False)
        svc.set_executor(
            lambda _t: RunOutcome(status="succeeded", message_id="m1", duration_ms=1)
        )

        svc.run_now(task.id)

        updated = svc.get_task(task.id)
        assert updated.enabled is False
        assert updated.last_status == "succeeded"


class TestMultiInstanceSync:
    def test_leader_applies_follower_create_update_delete(
        self, setup_test_db, tmp_path: Path
    ) -> None:
        leader = _service(setup_test_db, tmp_path / "leader")
        follower = _service(setup_test_db, tmp_path / "follower")

        task = follower.add_task(
            name="created on follower",
            task_type="recurring",
            schedule={"kind": "recurring", "cron": "0 * * * *"},
            session_id="sess-rel",
            content="ping",
            mode="deliver",
        )
        assert leader._sync_from_repository() >= 1  # noqa: SLF001
        assert leader.get_task(task.id).name == "created on follower"

        follower.update_task(task.id, name="renamed on follower")
        assert leader._sync_from_repository() >= 1  # noqa: SLF001
        assert leader.get_task(task.id).name == "renamed on follower"

        follower.delete_task(task.id)
        assert leader._sync_from_repository() >= 1  # noqa: SLF001
        with pytest.raises(KeyError):
            leader.get_task(task.id)

    def test_edit_rejected_while_claimed_by_another_instance(
        self, setup_test_db, tmp_path: Path
    ) -> None:
        leader = _service(setup_test_db, tmp_path / "leader")
        follower = _service(setup_test_db, tmp_path / "follower")
        task = follower.add_task(
            name="claimed task",
            task_type="recurring",
            schedule={"kind": "recurring", "cron": "0 * * * *"},
            session_id="sess-rel",
            content="ping",
            mode="deliver",
        )
        leader._sync_from_repository()  # noqa: SLF001
        assert leader._repository.try_claim(task.id)  # noqa: SLF001

        with pytest.raises(ValidationError):
            follower.update_task(task.id, name="should fail")

        leader._repository.release_claim(task.id)  # noqa: SLF001
