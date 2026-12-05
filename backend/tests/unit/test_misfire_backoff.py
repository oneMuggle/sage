"""M4 Misfire 处理 + 指数退避重试 单元测试。

覆盖：
- ``MisfirePolicy`` 数据模型与默认值
- ``_compute_backoff`` 指数退避函数（上限 + 抖动范围）
- ``_fire_scheduled`` 的 misfire skip / run_late / expire 三种策略
- ``_record_run`` 的连续失败计数与指数退避 next_run 覆盖
- 超过 ``RETRY_MAX_ATTEMPTS`` 后 recurring 任务被禁用
- 成功执行后连续失败计数器清零
- 一次性任务失败不重试（保持原有行为）
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import MagicMock

import pytest

from backend.domain.scheduler import (
    DEFAULT_MISFIRE_POLICY,
    MisfirePolicy,
    RunOutcome,
    ScheduledTask,
)
from backend.services.scheduler import (
    RETRY_BASE_MS,
    RETRY_CAP_MS,
    RETRY_MAX_ATTEMPTS,
    SchedulerService,
    _compute_backoff,
)


def _task(**overrides: Any) -> ScheduledTask:
    base: Dict[str, Any] = {
        "id": "task-mf01",
        "name": "mf test",
        "type": "recurring",
        "schedule": {"kind": "recurring", "cron": "* * * * *"},
        "session_id": "sess-mf",
        "content": "ping",
        "enabled": True,
        "created_at": 1700000000000,
        "mode": "execute",
    }
    base.update(overrides)
    return ScheduledTask(**base)


def _service(
    tmp_path: Path,
    *,
    misfire_policy: Optional[MisfirePolicy] = None,
    session_exists: bool = True,
) -> SchedulerService:
    msg_repo = MagicMock()
    sess_repo = MagicMock()
    sess_repo.exists = MagicMock(return_value=session_exists)
    return SchedulerService(
        store_path=tmp_path / "scheduled_tasks.json",
        message_repo=msg_repo,
        session_repo=sess_repo,
        misfire_policy=misfire_policy,
    )


# ---------- MisfirePolicy 数据模型 ----------


class TestMisfirePolicy:
    def test_default_values(self):
        policy = MisfirePolicy()
        assert policy.grace_ms == 300_000
        assert policy.on_miss == "skip"

    def test_custom_values(self):
        policy = MisfirePolicy(grace_ms=60_000, on_miss="expire")
        assert policy.grace_ms == 60_000
        assert policy.on_miss == "expire"

    def test_frozen(self):
        policy = MisfirePolicy()
        with pytest.raises(AttributeError):
            policy.grace_ms = 0  # type: ignore[misc]

    def test_module_default_is_instance(self):
        assert isinstance(DEFAULT_MISFIRE_POLICY, MisfirePolicy)
        assert DEFAULT_MISFIRE_POLICY.grace_ms == 300_000


# ---------- _compute_backoff ----------


class TestComputeBackoff:
    def test_attempt_zero_returns_base_with_jitter(self):
        result = _compute_backoff(0)
        assert RETRY_BASE_MS <= result <= RETRY_BASE_MS + RETRY_BASE_MS // 4

    def test_exponential_growth(self):
        b1 = _compute_backoff(1)
        b2 = _compute_backoff(2)
        assert b1 >= RETRY_BASE_MS * 2
        assert b2 >= RETRY_BASE_MS * 4

    def test_cap_at_retry_cap(self):
        result = _compute_backoff(20)
        max_allowed = RETRY_CAP_MS + RETRY_CAP_MS // 4
        assert result <= max_allowed

    def test_negative_attempt_clamped(self):
        result = _compute_backoff(-1)
        assert result >= RETRY_BASE_MS


# ---------- Misfire skip / run_late / expire ----------


class TestMisfireSkip:
    def test_overdue_task_is_skipped(self, tmp_path):
        svc = _service(tmp_path, misfire_policy=MisfirePolicy(grace_ms=1000, on_miss="skip"))
        past_ms = int(time.time() * 1000) - 60_000
        task = _task(next_run=past_ms)
        svc._tasks[task.id] = task

        svc._fire_scheduled(task)

        updated = svc._tasks[task.id]
        # Phase 1：misfire skip 落 "missed" 状态且不计失败（不再触发退避重试）。
        assert updated.last_status == "missed"
        assert "misfire" in (updated.last_error or "")
        assert "skip" in (updated.last_error or "")
        assert updated.enabled is True
        assert updated.next_run is not None
        assert updated.next_run > past_ms

    def test_within_grace_fires_normally(self, tmp_path):
        svc = _service(tmp_path, misfire_policy=MisfirePolicy(grace_ms=600_000, on_miss="skip"))
        past_ms = int(time.time() * 1000) - 1000
        task = _task(next_run=past_ms)
        svc._tasks[task.id] = task

        runner = MagicMock(return_value=RunOutcome(status="succeeded", message_id="m1", duration_ms=100))
        svc.set_executor(runner)

        svc._fire_scheduled(task)

        runner.assert_called_once()
        updated = svc._tasks[task.id]
        assert updated.last_status == "succeeded"

    def test_no_next_run_skips_misfire_check(self, tmp_path):
        svc = _service(tmp_path, misfire_policy=MisfirePolicy(grace_ms=0, on_miss="skip"))
        task = _task(next_run=None)
        svc._tasks[task.id] = task

        runner = MagicMock(return_value=RunOutcome(status="succeeded", message_id="m1", duration_ms=50))
        svc.set_executor(runner)

        svc._fire_scheduled(task)

        runner.assert_called_once()


class TestMisfireRunLate:
    def test_overdue_task_still_fires(self, tmp_path):
        svc = _service(tmp_path, misfire_policy=MisfirePolicy(grace_ms=1000, on_miss="run_late"))
        past_ms = int(time.time() * 1000) - 60_000
        task = _task(next_run=past_ms)
        svc._tasks[task.id] = task

        runner = MagicMock(return_value=RunOutcome(status="succeeded", message_id="m1", duration_ms=100))
        svc.set_executor(runner)

        svc._fire_scheduled(task)

        runner.assert_called_once()
        updated = svc._tasks[task.id]
        assert updated.last_status == "succeeded"


class TestMisfireExpire:
    def test_overdue_task_is_expired(self, tmp_path):
        svc = _service(tmp_path, misfire_policy=MisfirePolicy(grace_ms=1000, on_miss="expire"))
        past_ms = int(time.time() * 1000) - 60_000
        task = _task(next_run=past_ms)
        svc._tasks[task.id] = task

        svc._fire_scheduled(task)

        updated = svc._tasks[task.id]
        assert updated.enabled is False
        assert updated.last_status == "expired"
        assert "expired" in (updated.last_error or "")
        assert updated.next_run is None


# ---------- 指数退避重试 ----------


class TestExponentialBackoff:
    def test_first_failure_sets_backoff_next_run(self, tmp_path):
        svc = _service(tmp_path)
        task = _task()
        svc._tasks[task.id] = task

        runner = MagicMock(return_value=RunOutcome(status="failed", error="transient", duration_ms=100))
        svc.set_executor(runner)

        before_ms = int(time.time() * 1000)
        svc._fire(task)
        after_ms = int(time.time() * 1000)

        updated = svc._tasks[task.id]
        assert updated.last_status == "failed"
        assert updated.enabled is True
        assert updated.next_run is not None
        assert updated.next_run >= before_ms + RETRY_BASE_MS
        assert updated.next_run <= after_ms + RETRY_BASE_MS + RETRY_BASE_MS // 4 + 100

    def test_consecutive_failures_increment(self, tmp_path):
        svc = _service(tmp_path)
        task = _task()
        svc._tasks[task.id] = task

        runner = MagicMock(return_value=RunOutcome(status="failed", error="boom", duration_ms=10))
        svc.set_executor(runner)

        for _ in range(3):
            svc._fire(task)
            task = svc._tasks[task.id]

        assert svc._consecutive_failures[task.id] == 3

    def test_success_resets_failure_counter(self, tmp_path):
        svc = _service(tmp_path)
        task = _task()
        svc._tasks[task.id] = task

        fail_runner = MagicMock(return_value=RunOutcome(status="failed", error="boom", duration_ms=10))
        svc.set_executor(fail_runner)
        svc._fire(task)
        assert svc._consecutive_failures[task.id] == 1

        task = svc._tasks[task.id]
        ok_runner = MagicMock(return_value=RunOutcome(status="succeeded", message_id="m1", duration_ms=10))
        svc.set_executor(ok_runner)
        svc._fire(task)

        assert task.id not in svc._consecutive_failures

    def test_max_retries_disables_task(self, tmp_path):
        svc = _service(tmp_path)
        task = _task()
        svc._tasks[task.id] = task

        runner = MagicMock(return_value=RunOutcome(status="failed", error="permanent", duration_ms=10))
        svc.set_executor(runner)

        for _ in range(RETRY_MAX_ATTEMPTS):
            task = svc._tasks[task.id]
            svc._fire(task)

        updated = svc._tasks[task.id]
        assert updated.enabled is False
        assert updated.next_run is None
        assert "max retries" in (updated.last_error or "")

    def test_one_shot_failure_does_not_retry(self, tmp_path):
        svc = _service(tmp_path)
        task = _task(
            id="once-1",
            type="once",
            schedule={"kind": "once", "at": int(time.time() * 1000) + 60_000},
        )
        svc._tasks[task.id] = task

        runner = MagicMock(return_value=RunOutcome(status="failed", error="fail", duration_ms=10))
        svc.set_executor(runner)

        svc._fire(task)

        updated = svc._tasks[task.id]
        assert updated.enabled is False
        assert updated.next_run is None
        assert "[retry" not in (updated.last_error or "")


# ---------- run_now 不受 misfire 策略约束 ----------


class TestRunNowBypassesMisfire:
    def test_run_now_ignores_misfire(self, tmp_path):
        """run_now() 调用 _fire 而非 _fire_scheduled，不触发 misfire 检查。"""
        svc = _service(tmp_path, misfire_policy=MisfirePolicy(grace_ms=0, on_miss="expire"))
        past_ms = int(time.time() * 1000) - 60_000
        task = _task(next_run=past_ms)
        svc._tasks[task.id] = task

        runner = MagicMock(return_value=RunOutcome(status="succeeded", message_id="m1", duration_ms=10))
        svc.set_executor(runner)

        svc.run_now(task.id)

        runner.assert_called_once()
        updated = svc._tasks[task.id]
        assert updated.last_status == "succeeded"
