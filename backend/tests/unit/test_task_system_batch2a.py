"""批次 2A 回归测试：自然语言调度 / 事故冷却 / 闲时公平与告知 / 通知预算。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from backend.data.off_peak_repository import OffPeakRepository
from backend.domain.execution_conditions import IdleLevel
from backend.domain.off_peak import OffPeakStatus, create_off_peak_task
from backend.services import off_peak_service as off_peak_service_mod
from backend.services.notification_outbox import drain_outbox, push_notification
from backend.services.off_peak_service import OffPeakService
from backend.services.schedule_parser import (
    ScheduleParseError,
    parse_schedule_text,
)
from backend.services.scheduler_incidents import (
    SchedulerIncidentTracker,
    normalize_error_signature,
)
from backend.utils.timezones import utc_now

pytestmark = pytest.mark.unit


class TestScheduleParser:
    @pytest.mark.parametrize(
        ("text", "expected_cron"),
        [
            ("daily at 9am", "0 9 * * *"),
            ("every day at 09:30", "30 9 * * *"),
            ("weekdays at 9am", "0 9 * * 1-5"),
            ("every monday at 9am", "0 9 * * 1"),
            ("每天 9:00", "0 9 * * *"),
            ("工作日 9点", "0 9 * * 1-5"),
            ("每周一 9:00", "0 9 * * 1"),
            ("every 30m", "*/30 * * * *"),
            ("每30分钟", "*/30 * * * *"),
            ("every 2 hours", "0 */2 * * *"),
            ("0 8 * * *", "0 8 * * *"),
        ],
    )
    def test_cron_forms(self, text: str, expected_cron: str) -> None:
        parsed = parse_schedule_text(text)
        assert parsed["kind"] == "recurring"
        assert parsed["cron"] == expected_cron

    def test_relative_once_is_anchored_to_server_clock(self) -> None:
        now = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)  # noqa: UP017 — py3.10
        parsed = parse_schedule_text("in 30m", now=now)
        assert parsed["kind"] == "once"
        assert parsed["at"] == int(
            (now + timedelta(minutes=30)).timestamp() * 1000
        )
        parsed_cn = parse_schedule_text("30分钟后", now=now)
        assert parsed_cn["at"] == parsed["at"]

    def test_unknown_text_raises(self) -> None:
        with pytest.raises(ScheduleParseError):
            parse_schedule_text("随便什么时候")


class TestIncidentTracker:
    def test_signature_normalizes_volatile_numbers(self) -> None:
        assert normalize_error_signature("Timeout after 30s (0xAB12)") == (
            "timeout after #s (#)"
        )

    def test_cooldown_and_reminder(self) -> None:
        tracker = SchedulerIncidentTracker(
            alert_cooldown_seconds=3600, remind_after_seconds=86400
        )
        t0 = utc_now()
        assert tracker.observe_failure("task-1", "boom 123", now=t0) is True
        assert (
            tracker.observe_failure(
                "task-1", "boom 456", now=t0 + timedelta(minutes=5)
            )
            is False
        )
        assert (
            tracker.observe_failure(
                "task-1", "boom 789", now=t0 + timedelta(hours=24, seconds=1)
            )
            is True
        )
        tracker.observe_success("task-1", now=t0 + timedelta(hours=25))
        snapshot = tracker.snapshot()
        assert snapshot[0]["state"] == "resolved"
        assert (
            tracker.observe_failure(
                "task-1", "new error", now=t0 + timedelta(hours=26)
            )
            is True
        )


class TestOffPeakFairness:
    def test_priority_head_start_is_bounded(self, setup_test_db: Any) -> None:
        service = OffPeakService(repo=OffPeakRepository())
        now = utc_now()
        low = create_off_peak_task("sess-fair", "low", "p", IdleLevel.SHORT)
        low.priority = 0
        low.created_at = now - timedelta(seconds=300)
        service.repo.create(low)
        high = create_off_peak_task("sess-fair", "high", "p", IdleLevel.SHORT)
        high.priority = 10
        high.created_at = now
        service.repo.create(high)

        claimed = service.repo.claim_due(IdleLevel.SHORT, limit=1)
        assert claimed[0].task_id == low.task_id  # 等待足够久 → 低优先级胜出

    def test_higher_priority_wins_within_head_start(
        self, setup_test_db: Any
    ) -> None:
        service = OffPeakService(repo=OffPeakRepository())
        now = utc_now()
        low = create_off_peak_task("sess-fair2", "low", "p", IdleLevel.SHORT)
        low.priority = 0
        low.created_at = now - timedelta(seconds=60)
        service.repo.create(low)
        high = create_off_peak_task("sess-fair2", "high", "p", IdleLevel.SHORT)
        high.priority = 10
        high.created_at = now
        service.repo.create(high)

        claimed = service.repo.claim_due(IdleLevel.SHORT, limit=1)
        assert claimed[0].task_id == high.task_id

    def test_describe_tasks_exposes_wait_reason_and_position(
        self, setup_test_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        service = OffPeakService(repo=OffPeakRepository())
        first = service.create_task("sess-wait", "first", "p1", IdleLevel.SHORT)
        second = service.create_task("sess-wait", "second", "p2", IdleLevel.DEEP)
        retry_at = utc_now() + timedelta(minutes=5)
        service.repo.db.get_connection().execute(
            "UPDATE off_peak_tasks SET next_retry_at = ? WHERE task_id = ?",
            (retry_at.isoformat(), second.task_id),
        )
        service.repo.db.get_connection().commit()

        monkeypatch.setattr(
            off_peak_service_mod, "is_resource_available", lambda: False
        )
        described = service.describe_tasks(
            [first, service.repo.get(second.task_id)],
            idle_level=IdleLevel.SHORT,
        )
        by_id = {item["task_id"]: item for item in described}
        assert by_id[first.task_id]["wait_reason"] == "resource"
        assert by_id[second.task_id]["wait_reason"] == "backoff"
        assert by_id[first.task_id]["queue_position"] in (1, 2)


class TestRunningCancel:
    @pytest.mark.asyncio()
    async def test_cancel_running_task_marks_cancelled(
        self, setup_test_db: Any
    ) -> None:
        service = OffPeakService(repo=OffPeakRepository())
        service.create_task("sess-cancel", "long", "p", IdleLevel.SHORT)

        async def _executor(*_args: Any) -> str:
            await asyncio.sleep(30)
            return "sess-cancel"

        service.set_chat_executor(_executor)
        claimed = service.repo.claim_due(IdleLevel.SHORT, limit=1)
        runner = asyncio.create_task(
            service._execute_task(claimed[0])  # noqa: SLF001
        )
        await asyncio.sleep(0.05)

        assert await service.cancel_task_async(claimed[0].task_id) is True
        await asyncio.gather(runner, return_exceptions=True)

        task = service.repo.get(claimed[0].task_id)
        assert task is not None
        assert task.status is OffPeakStatus.CANCELLED


class TestNotificationBudget:
    def test_per_kind_limit_keeps_categories_fair(
        self, setup_test_db: Any
    ) -> None:
        for index in range(4):
            push_notification(
                "scheduled_task",
                f"s{index}",
                {"title": "scheduled", "created_at": utc_now().isoformat()},
            )
            push_notification(
                "off_peak_task",
                f"o{index}",
                {"title": "offpeak", "created_at": utc_now().isoformat()},
            )
        rows = drain_outbox(limit=10, per_kind_limit=2)
        counts: dict = {}
        for row in rows:
            counts[row["kind"]] = counts.get(row["kind"], 0) + 1
        assert counts.get("scheduled_task") == 2
        assert counts.get("off_peak_task") == 2
