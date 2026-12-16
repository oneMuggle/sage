"""Phase 0 任务系统正确性修复的回归测试。

覆盖（对应 docs/plans/2026-12-04_task-system-correctness.md）：
- GOAL 触发模式 / 执行条件 / 阻塞原因持久化（v30）
- GOAL 停止语义（pause 后循环不再继续）、预算耗尽收口、长轮心跳、窗口外重认领
- ConditionEvaluator 异步 NO_ACTIVE_TASKS（不再恒真）
- 调度器 register_to_scheduler 把检查协程投递到主循环
- 定时任务失败退避真正重排为 DateTrigger、成功后恢复 CronTrigger、跨重启保留退避
- Off-Peak resume_session / 退避 / 崩溃计次
- JobRegistry 终态清理、后台子代理并发超限显式失败、后台 shell owner 级联
"""

from __future__ import annotations

import asyncio
import time
from contextlib import suppress
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from sage_core import Message, Role

from backend.data.goal_repository import GoalRepository
from backend.data.off_peak_repository import (
    RETRY_CAP_SECONDS,
    OffPeakRepository,
    _retry_backoff_seconds,
)
from backend.domain.autonomous_goals import (
    ExecutionBudget,
    ExecutionRound,
    Goal,
    GoalStatus,
)
from backend.domain.execution_conditions import (
    ConditionType,
    ExecutionCondition,
    IdleLevel,
    TriggerMode,
)
from backend.domain.job import JobKind, JobSpec
from backend.domain.off_peak import OffPeakStatus, create_off_peak_task
from backend.domain.scheduler import RunOutcome, ScheduledTask
from backend.services import goal_service as goal_service_mod
from backend.services.autonomous_goal_scheduler import AutonomousGoalScheduler
from backend.services.checkpoint_manager import CheckpointReport
from backend.services.condition_evaluator import ConditionEvaluator
from backend.services.goal_service import GoalService
from backend.services.job_registry import (
    JobRegistry,
    get_job_registry,
    reset_job_registry,
)
from backend.services.off_peak_service import OffPeakService
from backend.services.scheduler import RETRY_BASE_MS, SchedulerService
from backend.tools.agent_background import start_background
from backend.tools.bash_session import BashSession, BashSessionRegistry
from backend.tools.context import (
    ToolExecutionContext,
    reset_tool_context,
    set_tool_context,
)
from backend.utils.timezones import utc_now

# ─── 通用 fake ──────────────────────────────────────────────────────


class FakeGoalRepo:
    """内存态 GoalRepository 替身（只实现执行循环用到的接口）。"""

    def __init__(self, goal: Goal) -> None:
        self.goal = goal
        self.released: List[str] = []
        self.heartbeats = 0
        self.try_claim_calls = 0
        self.updates = 0

    def get(self, goal_id: str) -> Optional[Goal]:
        return self.goal if self.goal.id == goal_id else None

    def update(self, goal: Goal) -> Goal:
        self.goal = goal
        self.updates += 1
        return goal

    def release_claim(self, goal_id: str) -> None:
        self.released.append(goal_id)

    def heartbeat_lease(self, goal_id: str, lease_seconds: int = 120) -> None:
        self.heartbeats += 1

    def try_claim(self, goal_id: str, lease_seconds: int = 120) -> Optional[Goal]:
        self.try_claim_calls += 1
        return self.goal

    def try_update_terminal_status(self, *args: Any, **kwargs: Any) -> bool:
        return False


def _report() -> CheckpointReport:
    return CheckpointReport(
        total=0, passed=0, failed=0, pending=0, results=[], progress_percentage=0.0
    )


class _LoopService(GoalService):
    """可控轮次的 GoalService：记录执行次数，可选在轮内翻转状态。"""

    def __init__(
        self,
        repo: FakeGoalRepo,
        time_window_manager: Any = None,
        pause_after_first_round: bool = False,
    ) -> None:
        super().__init__(
            goal_repository=repo,
            checkpoint_manager=MagicMock(),
            time_window_manager=time_window_manager or _AlwaysWindow(),
            verifier=MagicMock(),
        )
        self.checkpoint_mgr.verify_all = AsyncMock(return_value=_report())
        self.round_calls = 0
        self._pause_after_first_round = pause_after_first_round

    async def execute_round(self, goal_id: str) -> ExecutionRound:
        self.round_calls += 1
        if self._pause_after_first_round:
            self.goal_repo.goal.status = GoalStatus.PAUSED
        now = utc_now()
        return ExecutionRound(
            round_number=self.round_calls,
            started_at=now,
            completed_at=now,
            tasks_executed=1,
            tasks_succeeded=1,
        )

    async def _review_completion(self, goal: Goal, report: CheckpointReport) -> bool:
        return False


class _AlwaysWindow:
    def should_execute_now(self, goal: Goal, now: Any = None) -> bool:
        return True

    def get_next_execution_time(self, goal: Goal) -> Any:
        return utc_now()


class _WindowThatOpensAfterFirstCheck:
    """第一次检查不在窗口内，之后都在。"""

    def __init__(self) -> None:
        self.calls = 0

    def should_execute_now(self, goal: Goal, now: Any = None) -> bool:
        self.calls += 1
        return self.calls > 1

    def get_next_execution_time(self, goal: Goal) -> Any:
        return utc_now()


def _running_goal(**overrides: Any) -> Goal:
    base: Dict[str, Any] = {
        "id": "goal-loop",
        "name": "n",
        "description": "d",
        "status": GoalStatus.RUNNING,
        "budget": ExecutionBudget(max_rounds=10),
    }
    base.update(overrides)
    return Goal(**base)


# ─── T2 GOAL 持久化字段 ─────────────────────────────────────────────


class TestGoalRepositoryPersistence:
    def test_trigger_fields_roundtrip(self) -> None:
        repo = GoalRepository()
        goal = Goal(id="g-persist", name="n", description="d")
        goal.trigger_mode = TriggerMode.CONDITIONAL
        goal.execution_conditions = [
            ExecutionCondition(
                type=ConditionType.IDLE, params={"min_idle_minutes": 7}
            )
        ]
        goal.block_reason = {"code": "no-progress", "detail": "x"}
        repo.create(goal)

        loaded = repo.get("g-persist")
        assert loaded is not None
        assert loaded.trigger_mode is TriggerMode.CONDITIONAL
        assert loaded.execution_conditions[0].type is ConditionType.IDLE
        assert loaded.execution_conditions[0].params == {"min_idle_minutes": 7}
        assert loaded.block_reason == {"code": "no-progress", "detail": "x"}

        loaded.trigger_mode = TriggerMode.IMMEDIATE
        loaded.block_reason = None
        repo.update(loaded)

        reloaded = repo.get("g-persist")
        assert reloaded is not None
        assert reloaded.trigger_mode is TriggerMode.IMMEDIATE
        assert reloaded.block_reason is None


# ─── T3 GOAL 停止语义 / 心跳 / 窗口重认领 ──────────────────────────


class TestGoalExecutionControl:
    @pytest.mark.asyncio()
    async def test_pause_mid_round_stops_loop(self) -> None:
        goal = _running_goal()
        repo = FakeGoalRepo(goal)
        svc = _LoopService(repo, pause_after_first_round=True)

        await svc._execute_loop(goal.id)

        assert svc.round_calls == 1
        assert repo.goal.status is GoalStatus.PAUSED

    @pytest.mark.asyncio()
    async def test_budget_exhaustion_pauses_and_releases_claim(self) -> None:
        goal = _running_goal(budget=ExecutionBudget(max_rounds=0))
        repo = FakeGoalRepo(goal)
        svc = _LoopService(repo)

        await svc._execute_loop(goal.id)

        assert svc.round_calls == 0
        assert repo.goal.status is GoalStatus.PAUSED
        assert "达到执行预算上限" in (repo.goal.last_error or "")
        assert goal.id in repo.released

    @pytest.mark.asyncio()
    async def test_heartbeat_loop_renews_lease(self, monkeypatch) -> None:
        goal = _running_goal()
        repo = FakeGoalRepo(goal)
        svc = GoalService(goal_repository=repo)
        monkeypatch.setattr(
            goal_service_mod, "LOOP_HEARTBEAT_INTERVAL_SECONDS", 0.01
        )

        task = asyncio.create_task(svc._heartbeat_loop(goal.id))
        try:
            await asyncio.sleep(0.05)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        assert repo.heartbeats >= 1

    @pytest.mark.asyncio()
    async def test_window_wait_reclaims_before_continuing(self) -> None:
        goal = _running_goal()
        repo = FakeGoalRepo(goal)
        svc = _LoopService(
            repo,
            time_window_manager=_WindowThatOpensAfterFirstCheck(),
            pause_after_first_round=True,
        )

        await svc._execute_loop(goal.id)

        assert repo.try_claim_calls == 1
        assert svc.round_calls == 1
        assert goal.id in repo.released


# ─── T4 ConditionEvaluator 异步 + 调度器投递 ───────────────────────


class _GoalSvcForEvaluator:
    def __init__(self, goals: List[Goal], error: Optional[Exception] = None):
        self._goals = goals
        self._error = error

    async def list_goals(self, status: Any = None, limit: int = 50, offset: int = 0):
        if self._error is not None:
            raise self._error
        return self._goals


class TestConditionEvaluatorAsync:
    def _evaluator(self, goal_svc: Any) -> ConditionEvaluator:
        return ConditionEvaluator(
            idle_detector=MagicMock(),
            time_window_manager=MagicMock(),
            goal_service=goal_svc,
        )

    @pytest.mark.asyncio()
    async def test_no_active_tasks_false_when_running_goal_exists(self) -> None:
        ce = self._evaluator(_GoalSvcForEvaluator([_running_goal()]))
        cond = ExecutionCondition(type=ConditionType.NO_ACTIVE_TASKS)
        assert await ce.evaluate_all_async([cond]) is False

    @pytest.mark.asyncio()
    async def test_no_active_tasks_true_when_none_running(self) -> None:
        ce = self._evaluator(_GoalSvcForEvaluator([]))
        cond = ExecutionCondition(type=ConditionType.NO_ACTIVE_TASKS)
        assert await ce.evaluate_all_async([cond]) is True

    @pytest.mark.asyncio()
    async def test_query_failure_is_conservative(self) -> None:
        ce = self._evaluator(
            _GoalSvcForEvaluator([], error=RuntimeError("db down"))
        )
        cond = ExecutionCondition(type=ConditionType.NO_ACTIVE_TASKS)
        assert await ce.evaluate_all_async([cond]) is False


class TestSchedulerLoopDispatch:
    def test_register_dispatches_to_main_loop(self, monkeypatch) -> None:
        captured: Dict[str, Any] = {}

        class _FakeLoop:
            def is_running(self) -> bool:
                return True

        class _FakeFuture:
            def add_done_callback(self, cb: Any) -> None:
                captured["callback"] = cb

        def _fake_run_coroutine_threadsafe(coro: Any, loop: Any) -> _FakeFuture:
            captured["coro"] = coro
            captured["loop"] = loop
            coro.close()
            return _FakeFuture()

        monkeypatch.setattr(
            asyncio, "run_coroutine_threadsafe", _fake_run_coroutine_threadsafe
        )

        class _FakeScheduler:
            def register_system_task(self, name: str, fn: Any, cron_expr: str) -> None:
                captured["fn"] = fn

        scheduler = AutonomousGoalScheduler(
            goal_service=MagicMock(),
            time_window_manager=MagicMock(),
            idle_detector=MagicMock(),
            condition_evaluator=MagicMock(),
        )
        scheduler.register_to_scheduler(
            _FakeScheduler(), cron_expr="*/5 * * * *", loop=_FakeLoop()
        )

        captured["fn"]()

        assert "coro" in captured
        assert isinstance(captured["loop"], _FakeLoop)


# ─── T5 定时任务退避重排 ────────────────────────────────────────────


def _sched_task(**overrides: Any) -> ScheduledTask:
    base: Dict[str, Any] = {
        "id": "task-retry",
        "name": "retry test",
        "type": "recurring",
        "schedule": {"kind": "recurring", "cron": "* * * * *"},
        "session_id": "sess-sched",
        "content": "ping",
        "enabled": True,
        "created_at": 1700000000000,
        "mode": "execute",
    }
    base.update(overrides)
    return ScheduledTask(**base)


def _sched_service(tmp_path: Any) -> SchedulerService:
    msg_repo = MagicMock()
    sess_repo = MagicMock()
    sess_repo.exists = MagicMock(return_value=True)
    return SchedulerService(
        store_path=tmp_path / "scheduled_tasks.json",
        message_repo=msg_repo,
        session_repo=sess_repo,
    )


class TestSchedulerBackoffReschedule:
    def test_failure_reschedules_datertrigger_then_success_restores_cron(
        self, tmp_path: Any
    ) -> None:
        svc = _sched_service(tmp_path)
        task = _sched_task()
        svc._tasks[task.id] = task

        fail_runner = MagicMock(
            return_value=RunOutcome(status="failed", error="boom", duration_ms=10)
        )
        svc.set_executor(fail_runner)
        before_ms = int(time.time() * 1000)
        svc._fire(task)

        updated = svc._tasks[task.id]
        assert updated.next_run is not None
        assert updated.next_run >= before_ms + RETRY_BASE_MS

        job = svc._scheduler.get_job(task.id)
        assert job is not None
        assert isinstance(job.trigger, DateTrigger)

        ok_runner = MagicMock(
            return_value=RunOutcome(
                status="succeeded", message_id="m1", duration_ms=10
            )
        )
        svc.set_executor(ok_runner)
        svc._fire(updated)

        restored = svc._tasks[task.id]
        assert restored.last_status == "succeeded"
        restored_job = svc._scheduler.get_job(task.id)
        assert restored_job is not None
        assert isinstance(restored_job.trigger, CronTrigger)

    def test_restart_preserves_backoff_for_failed_task(self, tmp_path: Any) -> None:
        svc = _sched_service(tmp_path)
        future_ms = int(time.time() * 1000) + 60_000
        task = _sched_task(last_status="failed", next_run=future_ms)
        svc._tasks[task.id] = task

        svc._schedule_job(task)

        job = svc._scheduler.get_job(task.id)
        assert job is not None
        assert isinstance(job.trigger, DateTrigger)


# ─── T6 Off-Peak 语义 ────────────────────────────────────────────────


class TestOffPeakRepositorySemantics:
    def test_retry_backoff_is_monotonic_and_capped(self) -> None:
        assert _retry_backoff_seconds(1) == 30
        assert _retry_backoff_seconds(2) == 60
        assert _retry_backoff_seconds(3) == 120
        assert _retry_backoff_seconds(20) == RETRY_CAP_SECONDS

    def test_claim_skips_task_in_backoff_window(self) -> None:
        repo = OffPeakRepository()
        task = repo.create(
            create_off_peak_task(
                "sess-off", "t", "p", idle_level_required=IdleLevel.NONE
            )
        )
        conn = repo.db.get_connection()
        conn.execute(
            "UPDATE off_peak_tasks SET next_retry_at = ? WHERE task_id = ?",
            ((utc_now() + timedelta(minutes=10)).isoformat(), task.task_id),
        )
        conn.commit()

        assert repo.claim_due(idle_level=IdleLevel.DEEP) == []

        conn.execute(
            "UPDATE off_peak_tasks SET next_retry_at = NULL WHERE task_id = ?",
            (task.task_id,),
        )
        conn.commit()
        claimed = repo.claim_due(idle_level=IdleLevel.DEEP)
        assert [t.task_id for t in claimed] == [task.task_id]

    def test_recover_interrupted_counts_attempt(self) -> None:
        repo = OffPeakRepository()
        task = repo.create(
            create_off_peak_task("sess-off", "t", "p", max_retries=3)
        )
        conn = repo.db.get_connection()
        conn.execute(
            "UPDATE off_peak_tasks SET status = 'running' WHERE task_id = ?",
            (task.task_id,),
        )
        conn.commit()

        recovered = repo.recover_interrupted()

        assert recovered == [task.task_id]
        reloaded = repo.get(task.task_id)
        assert reloaded is not None
        assert reloaded.status is OffPeakStatus.QUEUED
        assert reloaded.retry_count == 1
        assert reloaded.next_retry_at is not None

    def test_recover_interrupted_fails_after_max_retries(self) -> None:
        repo = OffPeakRepository()
        task = repo.create(
            create_off_peak_task("sess-off", "t", "p", max_retries=0)
        )
        conn = repo.db.get_connection()
        conn.execute(
            "UPDATE off_peak_tasks SET status = 'running' WHERE task_id = ?",
            (task.task_id,),
        )
        conn.commit()

        assert repo.recover_interrupted() == []
        reloaded = repo.get(task.task_id)
        assert reloaded is not None
        assert reloaded.status is OffPeakStatus.FAILED


class TestOffPeakResumeSession:
    @pytest.mark.asyncio()
    async def test_new_session_mode_passes_flag_and_records_result(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            "backend.services.off_peak_service.is_resource_available",
            lambda: True,
        )
        svc = OffPeakService(repo=OffPeakRepository())
        task = svc.create_task(
            "sess-orig",
            "t",
            "p",
            idle_level_required=IdleLevel.NONE,
            resume_session=False,
        )
        seen: Dict[str, Any] = {}

        async def _executor(
            session_id: str,
            prompt: str,
            resume_session: bool,
            title: str,
        ) -> str:
            seen["session_id"] = session_id
            seen["resume_session"] = resume_session
            seen["title"] = title
            return "sess-new"

        svc.set_chat_executor(_executor)

        await svc.dispatch_due_tasks(idle_level=IdleLevel.DEEP)

        reloaded = svc.get_task(task.task_id)
        assert reloaded is not None
        assert reloaded.status is OffPeakStatus.COMPLETED
        assert reloaded.result_session_id == "sess-new"
        assert seen == {
            "session_id": "sess-orig",
            "resume_session": False,
            "title": "t",
        }


# ─── T7 后台任务统一 ────────────────────────────────────────────────


class TestJobRegistryPrune:
    def test_prune_terminal_removes_records_and_owner_index(self) -> None:
        registry = JobRegistry()
        job_id = registry.register(
            JobSpec(kind=JobKind.AGENT, label="x", owner_session_id="sess-1")
        )
        registry.complete(job_id)

        assert registry.prune_terminal(ttl_seconds=0) == 1
        assert registry.list_jobs() == []
        assert registry.list_jobs(owner="sess-1") == []

    def test_running_job_is_not_pruned(self) -> None:
        registry = JobRegistry()
        registry.register(
            JobSpec(kind=JobKind.AGENT, label="x", owner_session_id="sess-1")
        )
        assert registry.prune_terminal(ttl_seconds=0) == 0
        assert len(registry.list_jobs()) == 1


class TestBackgroundAgentLimit:
    @pytest.mark.asyncio()
    async def test_owner_limit_returns_explicit_failure(self) -> None:
        reset_job_registry()
        token = set_tool_context(
            ToolExecutionContext(
                session_id="sess-limit",
                stream_id="stream-limit",
                binding_generation=0,
                office_doc_scope=frozenset(),
            )
        )
        try:
            registry = get_job_registry()
            for _ in range(JobRegistry.MAX_CONCURRENT_PER_OWNER):
                registry.register(
                    JobSpec(
                        kind=JobKind.AGENT,
                        label="fill",
                        owner_session_id="sess-limit",
                    )
                )

            result = await start_background(
                tool=MagicMock(),
                resolver=lambda stream_id: object(),
                description="d",
                prompt="p",
                subagent_type=None,
            )

            assert result.success is False
            assert "background_agent_job_limit" in (result.error or "")
        finally:
            reset_tool_context(token)
            reset_job_registry()


class TestBashOwnerLifecycle:
    def test_terminate_owner_sessions_targets_only_owner(self) -> None:
        registry = BashSessionRegistry(max_sessions=10)
        for shell_id, owner in (("shell-a", "sess-1"), ("shell-b", "sess-2")):
            registry._sessions[shell_id] = BashSession(
                shell_id=shell_id,
                process=SimpleNamespace(pid=1),
                command="c",
                stdout_path="/tmp/out",
                stderr_path="/tmp/err",
                owner_session_id=owner,
            )
        terminated: List[str] = []
        registry.terminate = lambda shell_id, cap: terminated.append(shell_id)  # type: ignore[assignment]

        result = registry.terminate_owner_sessions("sess-1")

        assert result == ["shell-a"]
        assert terminated == ["shell-a"]


# ─── T8 Hex 续跑钩子 ────────────────────────────────────────────────


class TestHexContinuationHooks:
    @pytest.mark.asyncio()
    async def test_hex_chat_notifies_driver_started_then_settled(
        self, monkeypatch
    ) -> None:
        from starlette.requests import Request

        import backend.office.allowed_paths as allowed_paths_mod
        from backend.api import hex_routes
        from backend.services import goal_continuation_driver as driver_mod

        calls: List[Any] = []

        class _FakeDriver:
            def notify_user_run_started(self, session_id: str) -> None:
                calls.append(("started", session_id))

            def notify_session_settled(self, session_id: str) -> None:
                calls.append(("settled", session_id))

        async def _run_turn(
            session_id: str, message: Any, extra_system_messages: Any = None
        ) -> List[Message]:
            calls.append(("run_turn", session_id))
            return [Message(role=Role.ASSISTANT, content="ok")]

        monkeypatch.setattr(
            driver_mod, "get_continuation_driver", lambda: _FakeDriver()
        )
        monkeypatch.setattr(
            hex_routes, "resolve_attachments", AsyncMock(return_value=None)
        )
        monkeypatch.setattr(
            allowed_paths_mod, "get_session_allowed_paths", lambda session_id: []
        )

        request = Request(
            {
                "type": "http",
                "app": SimpleNamespace(state=SimpleNamespace()),
            }
        )
        req = hex_routes.ChatRequest(session_id="sess-hex", message="hi")
        svc = SimpleNamespace(run_turn=_run_turn)

        response = await hex_routes.chat(req, request, svc=svc)

        assert response.reply == "ok"
        assert calls == [
            ("started", "sess-hex"),
            ("run_turn", "sess-hex"),
            ("settled", "sess-hex"),
        ]
