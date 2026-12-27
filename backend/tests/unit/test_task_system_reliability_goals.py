"""批次 1D：目标任务可靠性回归测试。

覆盖 v36 行为：
- goal revision CAS（旧轮写回被拒绝）；
- stop_on_failure 本轮失败即熔断；
- 预算耗尽写入具体原因码（round/time/token）；
- goal_execution_rounds 轮次账本开/收口；
- 重启恢复写 PAUSED(restart) 并收口未完成轮次。
"""

from __future__ import annotations

import asyncio
from typing import Any, List
from unittest.mock import MagicMock

import pytest

from backend.data.goal_repository import GoalRepository
from backend.domain.autonomous_goals import (
    ExecutionBudget,
    ExecutionRound,
    GoalReasonCode,
    GoalStatus,
)
from backend.services.checkpoint_manager import CheckpointReport
from backend.services.goal_service import GoalService
from backend.utils.timezones import utc_now

pytestmark = pytest.mark.unit


class _FakeCheckpoints:
    async def verify_all(self, checkpoints: Any) -> CheckpointReport:
        return CheckpointReport(
            total=0,
            passed=0,
            failed=0,
            pending=0,
            results=[],
            progress_percentage=0.0,
        )


class _FakeWindow:
    def should_execute_now(self, goal: Any) -> bool:
        return True

    def get_next_execution_time(self, goal: Any) -> Any:
        return utc_now()


class _FailingRoundService(GoalService):
    async def execute_round(self, goal_id: str) -> ExecutionRound:  # noqa: D401
        now = utc_now()
        return ExecutionRound(
            round_number=1,
            started_at=now,
            completed_at=now,
            tasks_executed=1,
            tasks_succeeded=0,
            tasks_failed=1,
            error_message="boom",
        )


def _service(failing: bool = False) -> GoalService:
    kwargs = {
        "goal_repository": GoalRepository(),
        "checkpoint_manager": _FakeCheckpoints(),
        "time_window_manager": _FakeWindow(),
    }
    return _FailingRoundService(**kwargs) if failing else GoalService(**kwargs)


class TestRevisionCas:
    @pytest.mark.asyncio()
    async def test_stale_revision_write_is_rejected(self, setup_test_db) -> None:
        repo = GoalRepository()
        svc = _service()
        goal = await svc.create_goal("rev", "desc")
        rev0 = goal.revision

        first = repo.get(goal.id)
        assert first is not None
        first.name = "first"
        repo.update(first)  # revision + 1

        stale = repo.get(goal.id)
        assert stale is not None
        stale.revision = rev0
        stale.name = "stale"
        assert repo.update_cas(stale, rev0) is False
        assert repo.get(goal.id).name == "first"


class TestStopOnFailure:
    @pytest.mark.asyncio()
    async def test_failed_round_blocks_immediately(self, setup_test_db) -> None:
        svc = _service(failing=True)
        goal = await svc.create_goal(
            "stop",
            "desc",
            budget=ExecutionBudget(max_rounds=10, stop_on_failure=True),
        )

        assert await svc.run_single_round(goal.id) == "blocked"

        updated = svc.goal_repo.get(goal.id)
        assert updated is not None
        assert updated.status is GoalStatus.BLOCKED
        assert updated.status_reason["code"] == GoalReasonCode.STOP_ON_FAILURE

        rounds = svc.goal_repo.list_execution_rounds(goal.id)
        assert rounds
        assert rounds[0]["tasks_failed"] == 1
        assert rounds[0]["completed_at"] is not None


class TestBudgetReasonCodes:
    @pytest.mark.asyncio()
    async def test_round_limit_and_token_budget(self, setup_test_db) -> None:
        svc = _service()
        goal = await svc.create_goal(
            "budget", "desc", budget=ExecutionBudget(max_rounds=2)
        )
        goal.current_round = 2
        assert svc._budget_stop_reason(goal)["code"] == GoalReasonCode.ROUND_LIMIT

        goal.current_round = 0
        goal.budget = ExecutionBudget(max_rounds=10, max_tokens=10)
        goal.total_tokens_used = 10
        assert svc._budget_stop_reason(goal)["code"] == GoalReasonCode.TOKEN_BUDGET


class TestRestartRecovery:
    @pytest.mark.asyncio()
    async def test_reset_running_sets_restart_reason_and_closes_rounds(
        self, setup_test_db
    ) -> None:
        repo = GoalRepository()
        svc = _service()
        goal = await svc.create_goal("restart", "desc")
        claimed = repo.claim_and_start(goal.id, started_at=utc_now().isoformat())
        assert claimed is not None
        round_id = repo.begin_execution_round(goal.id, 1, utc_now())

        assert repo.reset_running_to_paused(goal.id) is True

        updated = repo.get(goal.id)
        assert updated.status is GoalStatus.PAUSED
        assert updated.status_reason["code"] == GoalReasonCode.RESTART

        rounds = repo.list_execution_rounds(goal.id)
        assert len(rounds) == 1
        assert rounds[0]["id"] == round_id
        assert rounds[0]["completed_at"] is not None


class TestSchedulerSingleFlight:
    @pytest.mark.asyncio()
    async def test_overlapping_ticks_run_only_once(self) -> None:
        """review H2：上一轮 tick 未结束时，重叠 tick 直接跳过。"""
        from backend.services.autonomous_goal_scheduler import (
            AutonomousGoalScheduler,
        )

        scheduler = AutonomousGoalScheduler(
            goal_service=MagicMock(),
            time_window_manager=MagicMock(),
            idle_detector=MagicMock(),
            condition_evaluator=MagicMock(),
        )
        calls: List[int] = []

        async def _slow_tick() -> None:
            calls.append(1)
            await asyncio.sleep(0.05)

        scheduler.check_and_start_pending_goals = _slow_tick  # type: ignore[method-assign]

        await asyncio.gather(
            scheduler.run_scheduler_tick(),
            scheduler.run_scheduler_tick(),
        )

        assert len(calls) == 1
