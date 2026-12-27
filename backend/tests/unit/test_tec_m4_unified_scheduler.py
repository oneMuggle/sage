"""TEC M4.1 统一调度测试 — TodoReminderScheduler 收编到 SchedulerService。

覆盖：
- SchedulerService.add_interval_job / add_oneshot_job / remove_shared_job
- TodoReminderScheduler(scheduler_service=svc) 在共享调度器上注册 job
- TodoReminderScheduler.stop() 从共享调度器摘除所有 job
- Precise trigger 通过共享服务注册
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List
from unittest.mock import MagicMock

from backend.scheduler.todo_reminder import (
    SCAN_INTERVAL_MINUTES,
    TodoReminderScheduler,
)


class _FakeSchedulerService:
    """Minimal stub that records add/remove calls without APScheduler."""

    def __init__(self) -> None:
        self.jobs: Dict[str, Dict[str, Any]] = {}
        self.removed: List[str] = []

    def add_interval_job(
        self, fn: Any, minutes: int, job_id: str, **kwargs: Any
    ) -> None:
        self.jobs[job_id] = {
            "type": "interval",
            "fn": fn,
            "minutes": minutes,
        }

    def add_oneshot_job(
        self, fn: Any, run_date: datetime, job_id: str, **kwargs: Any
    ) -> None:
        self.jobs[job_id] = {
            "type": "oneshot",
            "fn": fn,
            "run_date": run_date,
        }

    def remove_shared_job(self, job_id: str) -> None:
        self.jobs.pop(job_id, None)
        self.removed.append(job_id)


class _FakeTodoService:
    """Stub TodoService that returns empty results for all queries."""

    def refresh_effective_urgency(self) -> None:
        pass

    def get_unfired_24h_reminders(self) -> list:
        return []

    def get_unfired_1h_reminders(self) -> list:
        return []

    def get_overdue_todos(self) -> list:
        return []

    def get_custom_reminder_candidates(self) -> list:
        return []


class TestSchedulerServiceSharedJobs:
    """Tests for SchedulerService.add_interval_job/add_oneshot_job/remove_shared_job."""

    def test_add_interval_job(self) -> None:
        svc = _FakeSchedulerService()

        def fn() -> None:
            pass

        svc.add_interval_job(fn, minutes=15, job_id="test_interval")

        assert "test_interval" in svc.jobs
        assert svc.jobs["test_interval"]["type"] == "interval"
        assert svc.jobs["test_interval"]["minutes"] == 15

    def test_add_oneshot_job(self) -> None:
        svc = _FakeSchedulerService()

        def fn() -> None:
            pass

        run_date = datetime.now() + timedelta(minutes=5)
        svc.add_oneshot_job(fn, run_date=run_date, job_id="test_oneshot")

        assert "test_oneshot" in svc.jobs
        assert svc.jobs["test_oneshot"]["type"] == "oneshot"
        assert svc.jobs["test_oneshot"]["run_date"] == run_date

    def test_remove_shared_job(self) -> None:
        svc = _FakeSchedulerService()
        svc.add_interval_job(lambda: None, minutes=1, job_id="to_remove")
        assert "to_remove" in svc.jobs

        svc.remove_shared_job("to_remove")
        assert "to_remove" not in svc.jobs
        assert "to_remove" in svc.removed

    def test_remove_nonexistent_job_is_noop(self) -> None:
        svc = _FakeSchedulerService()
        svc.remove_shared_job("nonexistent")
        assert "nonexistent" in svc.removed


class TestTodoReminderSchedulerShared:
    """TodoReminderScheduler with scheduler_service uses shared jobs."""

    def test_start_registers_periodic_and_startup_on_shared(self) -> None:
        svc = _FakeSchedulerService()
        todo_svc = _FakeTodoService()
        scheduler = TodoReminderScheduler(todo_svc, scheduler_service=svc)

        scheduler.start()

        assert "todo_periodic_scan" in svc.jobs
        assert "todo_startup_scan" in svc.jobs
        assert svc.jobs["todo_periodic_scan"]["minutes"] == SCAN_INTERVAL_MINUTES
        assert svc.jobs["todo_startup_scan"]["type"] == "oneshot"

    def test_start_does_not_create_private_scheduler(self) -> None:
        svc = _FakeSchedulerService()
        todo_svc = _FakeTodoService()
        scheduler = TodoReminderScheduler(todo_svc, scheduler_service=svc)

        assert scheduler.scheduler is None

    def test_stop_removes_all_jobs_from_shared(self) -> None:
        svc = _FakeSchedulerService()
        todo_svc = _FakeTodoService()
        scheduler = TodoReminderScheduler(todo_svc, scheduler_service=svc)

        scheduler.start()
        assert len(svc.jobs) == 2

        scheduler.stop()
        assert len(svc.jobs) == 0
        assert "todo_periodic_scan" in svc.removed
        assert "todo_startup_scan" in svc.removed

    def test_precise_trigger_uses_shared_service(self) -> None:
        svc = _FakeSchedulerService()
        todo_svc = _FakeTodoService()
        scheduler = TodoReminderScheduler(todo_svc, scheduler_service=svc)
        scheduler.start()

        todo = MagicMock()
        todo.id = 42
        todo.due_at = (datetime.now() + timedelta(minutes=10)).isoformat()

        scheduler._register_precise_trigger(todo)

        assert "todo_precise_42" in svc.jobs
        assert svc.jobs["todo_precise_42"]["type"] == "oneshot"

    def test_precise_trigger_removed_on_stop(self) -> None:
        svc = _FakeSchedulerService()
        todo_svc = _FakeTodoService()
        scheduler = TodoReminderScheduler(todo_svc, scheduler_service=svc)
        scheduler.start()

        todo = MagicMock()
        todo.id = 99
        todo.due_at = (datetime.now() + timedelta(minutes=10)).isoformat()
        scheduler._register_precise_trigger(todo)
        assert "todo_precise_99" in svc.jobs

        scheduler.stop()
        assert "todo_precise_99" not in svc.jobs

    def test_backward_compat_no_shared_uses_private_scheduler(self) -> None:
        """When scheduler_service is None, a private BackgroundScheduler is created."""
        todo_svc = _FakeTodoService()
        scheduler = TodoReminderScheduler(todo_svc, scheduler_service=None)

        assert scheduler.scheduler is not None
        from apscheduler.schedulers.background import BackgroundScheduler

        assert isinstance(scheduler.scheduler, BackgroundScheduler)
