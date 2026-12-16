"""B2 批次：TaskRunLedger 接线 + advance-before-execute + 崩溃恢复测试。

覆盖七组行为（对应 plan T10 测试矩阵）：

1. ``TestSchedulerLedgerWiring`` — ``_fire()`` 在认领成功后 begin；成功 finish；
   失败 fail；认领失败不产生 phantom 行；ledger 故障不阻断执行。
2. ``TestAdvanceBeforeExecute`` — executor 执行中读到 ``last_status='running'``；
   禁用任务不被 advance。
3. ``TestOffPeakLedgerWiring`` — 每次尝试一对 begin/finish-fail；重试产生独立
   run_id；无 executor 落 failed 行。
4. ``TestEvolutionLedgerWiring`` — 成功 / 失败 / 取消三个出口点都有 ledger；
   互斥命中（重复运行）不产生行。
5. ``TestCrashRecovery`` — ``scheduled_tasks.last_status='running'`` 与
   ``task_run_ledger.state='running'`` 两路孤儿都收口为 failed，且幂等。
6. ``TestDoctorEnhancement`` — doctor 快照含 ledger 衍生字段 +
   ``consecutive_failures_snapshot`` / ``currently_running``；error 截断 + 脱敏。
7. ``TestReadEndpoint`` — ``GET /scheduled/runs`` 分页结构 / 枚举过滤 / 422 /
   ledger 未初始化 503；不返回 prompt / content。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, List
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.scheduled_router import build_router
from backend.data.off_peak_repository import OffPeakRepository
from backend.domain.execution_conditions import IdleLevel
from backend.domain.scheduler import RunOutcome, ScheduledTask
from backend.scheduler.evolution import EvolutionTaskCancelled
from backend.scheduler.evolution_run_registry import get_evolution_run_registry
from backend.scheduler.evolution_runner import run_evolution_task
from backend.services import scheduler as scheduler_mod
from backend.services.off_peak_service import OffPeakService
from backend.services.scheduler import SchedulerService, ValidationError
from backend.services.scheduler_doctor import (
    get_ledger_stats,
    get_snapshot,
    sanitize_run_record,
)
from backend.services.task_core import TaskKind, TaskState, run_ledger as run_ledger_mod
from backend.services.task_core.run_ledger import TaskRunRecord
from backend.services.task_recovery import (
    recover_interrupted_scheduled_tasks,
    recover_orphaned_ledger_runs,
)

pytestmark = pytest.mark.unit


# ---------- fixtures / helpers ----------


@pytest.fixture()
def ledger(setup_test_db):
    """把进程级 ledger 单例绑定到当前测试库，并在结束时还原。"""
    previous = run_ledger_mod.get_task_run_ledger()
    instance = run_ledger_mod.init_task_run_ledger(setup_test_db)
    yield instance
    run_ledger_mod._global_ledger = previous


@pytest.fixture()
def scheduler_service(tmp_path: Path, setup_test_db, ledger) -> SchedulerService:
    """带真实 SQLite 仓储的 SchedulerService（认领 / 持久化走真实路径）。"""
    message_repo = MagicMock()
    message_repo.insert = MagicMock(return_value={"id": "msg-1"})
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


@pytest.fixture()
def off_peak_service(ledger) -> OffPeakService:
    """OffPeakService 使用全局测试库（含 v27 off_peak_tasks 迁移）。"""
    return OffPeakService(repo=OffPeakRepository())


@pytest.fixture(autouse=True)
def _reset_evolution_registry():
    """进化运行注册表是进程级单例，逐用例重置避免互斥状态串味。"""
    get_evolution_run_registry().reset()
    yield
    get_evolution_run_registry().reset()


def _add_task(svc: SchedulerService) -> ScheduledTask:
    return svc.add_task(
        name="daily check",
        task_type="recurring",
        schedule={"kind": "recurring", "cron": "* * * * *"},
        session_id="sess-abc",
        content="ping",
        mode="execute",
    )


def _last_status(db: Any, task_id: str) -> Any:
    row = db.get_connection().execute(
        "SELECT last_status FROM scheduled_tasks WHERE id = ?", (task_id,)
    ).fetchone()
    return row["last_status"] if row else None


def _rows(ledger: Any, **kwargs: Any) -> List[TaskRunRecord]:
    return ledger.list_recent(limit=100, **kwargs)


def _api_client() -> TestClient:
    app = FastAPI()
    app.include_router(build_router(lambda: None), prefix="/api/v1")
    return TestClient(app)


class _FakeEvolutionTask:
    """最小进化任务桩：只实现 runner 用到的接口。"""

    def __init__(
        self,
        result: object = None,
        error: Exception = None,
        cancelled: bool = False,
    ) -> None:
        self._result = result
        self._error = error
        self._cancelled = cancelled

    def set_progress_reporter(self, reporter: Any) -> None:  # noqa: ANN401 — 接口契约
        pass

    def set_cancel_check(self, checker: Any) -> None:  # noqa: ANN401 — 接口契约
        pass

    def run(self) -> object:
        if self._cancelled:
            raise EvolutionTaskCancelled()
        if self._error is not None:
            raise self._error
        return self._result


# ---------- 1. scheduler 接线 ----------


class TestSchedulerLedgerWiring:
    def test_success_writes_completed_row(
        self, scheduler_service: SchedulerService, ledger: Any
    ) -> None:
        task = _add_task(scheduler_service)
        scheduler_service.set_executor(
            lambda t: RunOutcome(status="succeeded", message_id="m1", duration_ms=1200)
        )

        scheduler_service.run_now(task.id)

        rows = _rows(ledger, task_kind=TaskKind.SCHEDULED)
        assert len(rows) == 1
        assert rows[0].state == TaskState.COMPLETED.value
        assert rows[0].task_name == "daily check"
        assert rows[0].session_id == "sess-abc"
        assert rows[0].seconds_used == pytest.approx(1.2)

    def test_failure_writes_failed_row(
        self, scheduler_service: SchedulerService, ledger: Any
    ) -> None:
        task = _add_task(scheduler_service)
        scheduler_service.set_executor(
            lambda t: RunOutcome(status="failed", error="boom", duration_ms=500)
        )

        scheduler_service.run_now(task.id)

        rows = _rows(ledger, task_kind=TaskKind.SCHEDULED)
        assert len(rows) == 1
        assert rows[0].state == TaskState.FAILED.value
        assert rows[0].error == "boom"

    def test_claim_failure_writes_no_phantom_row(
        self, scheduler_service: SchedulerService, ledger: Any
    ) -> None:
        task = _add_task(scheduler_service)
        # 预先占住 SQL 认领，模拟另一执行者正在跑同一任务。
        assert scheduler_service._repository.try_claim(task.id) is True

        with pytest.raises(ValidationError):
            scheduler_service.run_now(task.id)

        # 认领失败不得产生 ledger 行，也不得 advance last_status。
        assert _rows(ledger, task_kind=TaskKind.SCHEDULED) == []
        assert scheduler_service._repository.find_running_last_status() == []

    def test_ledger_failure_does_not_block_execution(
        self, scheduler_service: SchedulerService, ledger: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        task = _add_task(scheduler_service)
        monkeypatch.setattr(
            ledger, "begin", MagicMock(side_effect=RuntimeError("ledger down"))
        )
        scheduler_service.set_executor(
            lambda t: RunOutcome(status="succeeded", message_id="m1", duration_ms=10)
        )

        scheduler_service.run_now(task.id)

        assert scheduler_service.get_task(task.id).last_status == "succeeded"
        assert _rows(ledger) == []


# ---------- 2. advance-before-execute ----------


class TestAdvanceBeforeExecute:
    def test_executor_observes_running_status(
        self, scheduler_service: SchedulerService, setup_test_db: Any
    ) -> None:
        task = _add_task(scheduler_service)
        seen = {}

        def runner(t: ScheduledTask) -> RunOutcome:
            seen["status"] = _last_status(setup_test_db, t.id)
            return RunOutcome(status="succeeded", message_id="m1", duration_ms=10)

        scheduler_service.set_executor(runner)
        scheduler_service.run_now(task.id)

        assert seen["status"] == "running"
        assert _last_status(setup_test_db, task.id) == "succeeded"

    def test_disabled_task_is_not_advanced(
        self, scheduler_service: SchedulerService, setup_test_db: Any
    ) -> None:
        task = _add_task(scheduler_service)
        scheduler_service.update_task(task.id, enabled=False)

        assert scheduler_service._repository.set_last_status_running(task.id) is False
        assert _last_status(setup_test_db, task.id) == "never"


# ---------- 3. off-peak 接线 ----------


class TestOffPeakLedgerWiring:
    @pytest.fixture(autouse=True)
    def _resource_gate_permissive(self, monkeypatch):
        monkeypatch.setattr(
            "backend.services.off_peak_service.is_resource_available",
            lambda: True,
        )

    @pytest.mark.asyncio()
    async def test_success_writes_completed_row(
        self, off_peak_service: OffPeakService, ledger: Any
    ) -> None:
        off_peak_service.create_task(
            "sess-1", "nightly", "p", idle_level_required=IdleLevel.NONE
        )

        async def _ok(
            session_id: str,
            prompt: str,
            resume_session: bool,
            title: str,
        ) -> str:
            return session_id

        off_peak_service.set_chat_executor(_ok)
        await off_peak_service.dispatch_due_tasks(idle_level=IdleLevel.DEEP)

        rows = _rows(ledger, task_kind=TaskKind.OFF_PEAK)
        assert len(rows) == 1
        assert rows[0].state == TaskState.COMPLETED.value
        assert rows[0].task_name == "nightly"
        assert rows[0].session_id == "sess-1"

    @pytest.mark.asyncio()
    async def test_retry_writes_distinct_failed_rows(
        self, off_peak_service: OffPeakService, ledger: Any
    ) -> None:
        off_peak_service.create_task(
            "sess-1",
            "retried",
            "p",
            idle_level_required=IdleLevel.NONE,
            max_retries=1,
        )

        async def _boom(
            session_id: str,
            prompt: str,
            resume_session: bool,
            title: str,
        ) -> str:
            raise RuntimeError("boom")

        off_peak_service.set_chat_executor(_boom)
        # 第一次失败 → retry 后进入退避排队；把退避时间拨到过去再跑第二次，
        # 第二次失败 → 超过上限落 FAILED。
        await off_peak_service.dispatch_due_tasks(idle_level=IdleLevel.DEEP)
        conn = off_peak_service.repo.db.get_connection()
        conn.execute(
            "UPDATE off_peak_tasks SET next_retry_at = NULL WHERE session_id = ?",
            ("sess-1",),
        )
        conn.commit()
        await off_peak_service.dispatch_due_tasks(idle_level=IdleLevel.DEEP)

        rows = _rows(ledger, task_kind=TaskKind.OFF_PEAK)
        assert len(rows) == 2
        assert len({r.id for r in rows}) == 2
        assert all(r.state == TaskState.FAILED.value for r in rows)

    @pytest.mark.asyncio()
    async def test_missing_executor_writes_failed_row(
        self, off_peak_service: OffPeakService, ledger: Any
    ) -> None:
        off_peak_service.create_task(
            "sess-1", "noexec", "p", idle_level_required=IdleLevel.NONE
        )

        await off_peak_service.dispatch_due_tasks(idle_level=IdleLevel.DEEP)

        rows = _rows(ledger, task_kind=TaskKind.OFF_PEAK)
        assert len(rows) == 1
        assert rows[0].state == TaskState.FAILED.value
        assert "executor" in (rows[0].error or "")


# ---------- 4. evolution 接线 ----------


class TestEvolutionLedgerWiring:
    def test_success_writes_completed_row(self, ledger: Any) -> None:
        result = run_evolution_task("daily_summary", _FakeEvolutionTask({"total": 2}))

        assert result == {"total": 2}
        rows = _rows(ledger, task_kind=TaskKind.EVOLUTION)
        assert len(rows) == 1
        assert rows[0].state == TaskState.COMPLETED.value
        assert rows[0].task_name == "daily_summary"

    def test_failure_writes_failed_row(self, ledger: Any) -> None:
        result = run_evolution_task(
            "memory_pruning", _FakeEvolutionTask(error=RuntimeError("boom"))
        )

        assert result is None
        rows = _rows(ledger, task_kind=TaskKind.EVOLUTION)
        assert len(rows) == 1
        assert rows[0].state == TaskState.FAILED.value
        assert rows[0].error == "boom"

    def test_cancelled_writes_cancelled_row(self, ledger: Any) -> None:
        result = run_evolution_task(
            "skill_consolidation", _FakeEvolutionTask(cancelled=True)
        )

        assert result is None
        rows = _rows(ledger, task_kind=TaskKind.EVOLUTION)
        assert len(rows) == 1
        assert rows[0].state == TaskState.CANCELLED.value

    def test_duplicate_run_writes_no_row(self, ledger: Any) -> None:
        # 抢占注册表互斥槽：runner 应在 ledger.begin 之前提前返回。
        assert get_evolution_run_registry().begin("memory_reflection", "scheduled")

        result = run_evolution_task("memory_reflection", _FakeEvolutionTask({}))

        assert result is None
        assert _rows(ledger, task_kind=TaskKind.EVOLUTION) == []


# ---------- 5. 崩溃恢复 ----------


class TestCrashRecovery:
    def test_scheduled_running_falls_back_to_failed(
        self, scheduler_service: SchedulerService, setup_test_db: Any
    ) -> None:
        task = _add_task(scheduler_service)
        repo = scheduler_service._repository
        assert repo.set_last_status_running(task.id) is True
        assert _last_status(setup_test_db, task.id) == "running"
        assert repo.find_running_last_status() == [task.id]

        recovered = recover_interrupted_scheduled_tasks(repo)

        assert recovered == 1
        row = setup_test_db.get_connection().execute(
            "SELECT last_status, last_error FROM scheduled_tasks WHERE id = ?",
            (task.id,),
        ).fetchone()
        assert row["last_status"] == "failed"
        assert row["last_error"] == "进程中断"

    def test_scheduled_recovery_is_idempotent(
        self, scheduler_service: SchedulerService, ledger: Any
    ) -> None:
        task = _add_task(scheduler_service)
        repo = scheduler_service._repository
        repo.set_last_status_running(task.id)

        assert recover_interrupted_scheduled_tasks(repo) == 1
        assert recover_interrupted_scheduled_tasks(repo) == 0

    def test_ledger_orphans_marked_failed(self, ledger: Any) -> None:
        run_id = ledger.begin(TaskKind.SCHEDULED, "orphan", session_id="sess-abc")

        assert recover_orphaned_ledger_runs() == 1

        record = ledger.get(run_id)
        assert record.state == TaskState.FAILED.value
        assert record.error == "进程中断/未正常终结"
        assert recover_orphaned_ledger_runs() == 0

    def test_ledger_recovery_noop_without_ledger(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(run_ledger_mod, "get_task_run_ledger", lambda: None)

        assert recover_orphaned_ledger_runs() == 0


# ---------- 6. doctor 增强 ----------


class TestDoctorEnhancement:
    def test_ledger_stats_shape(self, ledger: Any) -> None:
        run_id = ledger.begin(TaskKind.SCHEDULED, "doctor row", session_id="s")
        ledger.finish(run_id, TaskState.COMPLETED, seconds_used=2.0)

        stats = get_ledger_stats()

        assert stats["ledger_avg_seconds"] == 2.0
        assert stats["ledger_orphan_running_count"] == 0
        assert stats["ledger_kind_counts"] == {"scheduled": 1}
        assert len(stats["ledger_recent_runs"]) == 1
        assert stats["ledger_recent_runs"][0]["task_name"] == "doctor row"

    def test_snapshot_exposes_failures_and_running(
        self, scheduler_service: SchedulerService
    ) -> None:
        task = _add_task(scheduler_service)
        snapshots = []

        def runner(t: ScheduledTask) -> RunOutcome:
            snapshots.append(scheduler_service.get_doctor_snapshot())
            return RunOutcome(status="failed", error="boom", duration_ms=10)

        scheduler_service.set_executor(runner)
        # 非手动触发路径（run_now 使用独立台账，不计入连续失败/退避）。
        scheduler_service._fire(task)

        assert task.id in snapshots[0]["currently_running"]
        snap = scheduler_service.get_doctor_snapshot()
        assert snap["consecutive_failures_snapshot"] == {task.id: 1}
        assert snap["currently_running"] == []

    def test_get_snapshot_merges_ledger_fields(
        self,
        scheduler_service: SchedulerService,
        ledger: Any,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        run_id = ledger.begin(TaskKind.SCHEDULED, "merged")
        ledger.finish(run_id, TaskState.COMPLETED, seconds_used=1.0)
        monkeypatch.setattr(
            scheduler_mod, "get_scheduler_service", lambda: scheduler_service
        )

        snap = get_snapshot()

        assert "ledger_recent_runs" in snap
        assert "ledger_kind_counts" in snap
        assert "consecutive_failures_snapshot" in snap
        assert "currently_running" in snap
        assert snap["ledger_kind_counts"] == {"scheduled": 1}

    def test_sanitize_truncates_error(self, ledger: Any) -> None:
        run_id = ledger.begin(TaskKind.SCHEDULED, "long")
        ledger.fail(run_id, "e" * 150)

        sanitized = sanitize_run_record(ledger.get(run_id))

        assert len(sanitized["error"]) == 100

    def test_sanitize_redacts_payload_terms(self, ledger: Any) -> None:
        run_id = ledger.begin(TaskKind.SCHEDULED, "leaky")
        ledger.fail(run_id, "failed to send prompt content")

        sanitized = sanitize_run_record(ledger.get(run_id))

        assert sanitized["error"] == "[redacted]"
        assert "prompt" not in sanitized
        assert "content" not in sanitized


# ---------- 7. 读取端点 ----------


class TestReadEndpoint:
    def test_returns_paginated_shape(self, ledger: Any) -> None:
        run_id = ledger.begin(TaskKind.SCHEDULED, "api row", session_id="s")
        ledger.finish(run_id, TaskState.COMPLETED, seconds_used=1.0)

        resp = _api_client().get("/api/v1/scheduled/runs")

        assert resp.status_code == 200
        body = resp.json()
        assert body["count"] == 1
        assert body["runs"][0]["task_name"] == "api row"
        assert "prompt" not in body["runs"][0]
        assert "content" not in body["runs"][0]

    def test_filters_by_kind_and_state(self, ledger: Any) -> None:
        first = ledger.begin(TaskKind.SCHEDULED, "sched")
        ledger.finish(first, TaskState.COMPLETED)
        second = ledger.begin(TaskKind.EVOLUTION, "evo")
        ledger.fail(second, "boom")

        resp = _api_client().get(
            "/api/v1/scheduled/runs",
            params={"task_kind": "scheduled", "state": "completed"},
        )

        body = resp.json()
        assert body["count"] == 1
        assert body["runs"][0]["task_name"] == "sched"

    def test_invalid_enum_returns_422(self, ledger: Any) -> None:
        client = _api_client()

        assert (
            client.get(
                "/api/v1/scheduled/runs", params={"task_kind": "nope"}
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/api/v1/scheduled/runs", params={"state": "nope"}
            ).status_code
            == 422
        )

    def test_returns_503_when_ledger_missing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(run_ledger_mod, "get_task_run_ledger", lambda: None)

        assert _api_client().get("/api/v1/scheduled/runs").status_code == 503
