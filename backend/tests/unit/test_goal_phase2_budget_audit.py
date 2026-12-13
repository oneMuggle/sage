"""Phase 2 批次 2b：active-seconds 预算（wait barrier）、同因熔断、审计轮终审。"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, List, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.domain.autonomous_goals import (
    ExecutionBudget,
    ExecutionRound,
    Goal,
    GoalStatus,
)
from backend.services import goal_service as goal_service_mod
from backend.services.checkpoint_manager import CheckpointReport
from backend.services.goal_service import GoalService
from backend.services.goal_verifier import VerifierVerdict
from backend.utils.timezones import utc_now


class FakeGoalRepo:
    """内存态 GoalRepository 替身（执行循环所需子集）。"""

    def __init__(self, goal: Goal) -> None:
        self.goal = goal
        self.released: List[str] = []

    def get(self, goal_id: str) -> Optional[Goal]:
        return self.goal if self.goal.id == goal_id else None

    def update(self, goal: Goal) -> Goal:
        self.goal = goal
        return goal

    def release_claim(self, goal_id: str) -> None:
        self.released.append(goal_id)

    def heartbeat_lease(self, goal_id: str, lease_seconds: int = 120) -> None:
        pass

    def try_claim(self, goal_id: str, lease_seconds: int = 120) -> Optional[Goal]:
        return self.goal

    def try_update_terminal_status(self, *args: Any, **kwargs: Any) -> bool:
        return False


def _report(percentage: float = 0.0) -> CheckpointReport:
    return CheckpointReport(
        total=0,
        passed=0,
        failed=0,
        pending=0,
        results=[],
        progress_percentage=percentage,
    )


class _AlwaysWindow:
    def should_execute_now(self, goal: Goal, now: Any = None) -> bool:
        return True

    def get_next_execution_time(self, goal: Goal) -> Any:
        return utc_now()


class _LoopService(GoalService):
    """可控轮次结果的执行循环服务。"""

    def __init__(
        self,
        repo: FakeGoalRepo,
        errors: Optional[List[Optional[str]]] = None,
        tasks_succeeded: int = 0,
        verifier: Optional[Any] = None,
    ) -> None:
        super().__init__(
            goal_repository=repo,
            checkpoint_manager=MagicMock(),
            time_window_manager=_AlwaysWindow(),
            verifier=verifier or MagicMock(),
        )
        self.checkpoint_mgr.verify_all = AsyncMock(return_value=_report())
        self._errors = list(errors or [])
        self.round_calls = 0
        self._tasks_succeeded = tasks_succeeded

    async def execute_round(self, goal_id: str) -> ExecutionRound:
        self.round_calls += 1
        error = None
        if self._errors:
            error = self._errors.pop(0)
        now = utc_now()
        return ExecutionRound(
            round_number=self.round_calls,
            started_at=now,
            completed_at=now,
            tasks_executed=1,
            tasks_succeeded=self._tasks_succeeded,
            error_message=error,
        )

    async def _review_completion(self, goal: Goal, report: CheckpointReport) -> bool:
        return False


def _running_goal(**overrides: Any) -> Goal:
    base: dict = {
        "id": "goal-2b",
        "name": "预算目标",
        "description": "d",
        "status": GoalStatus.RUNNING,
        "budget": ExecutionBudget(max_rounds=10),
    }
    base.update(overrides)
    return Goal(**base)


def _round(
    number: int,
    error: Optional[str] = None,
    started: Any = None,
    completed: Any = None,
) -> ExecutionRound:
    now = utc_now()
    return ExecutionRound(
        round_number=number,
        started_at=started or now,
        completed_at=completed or now,
        tasks_executed=1,
        error_message=error,
    )


class TestActiveSecondsBudget:
    @pytest.mark.asyncio()
    async def test_wall_clock_wait_does_not_consume_budget(self) -> None:
        """started_at 在 100 小时前但没有任何执行轮 → 时长预算未耗尽。"""
        goal = _running_goal(
            budget=ExecutionBudget(max_rounds=10, max_hours=8.0),
            started_at=utc_now() - timedelta(hours=100),
        )
        svc = GoalService(goal_repository=FakeGoalRepo(goal))

        assert await svc._should_continue(goal) is True

    @pytest.mark.asyncio()
    async def test_active_seconds_budget_exhausted_by_rounds(self) -> None:
        """已完成轮次的执行时长累计超过 max_hours → 预算耗尽。"""
        base = utc_now() - timedelta(hours=20)
        goal = _running_goal(
            budget=ExecutionBudget(max_rounds=10, max_hours=8.0),
            rounds=[
                _round(1, started=base, completed=base + timedelta(hours=5)),
                _round(2, started=base, completed=base + timedelta(hours=4)),
            ],
        )
        svc = GoalService(goal_repository=FakeGoalRepo(goal))

        assert await svc._should_continue(goal) is False

    def test_active_seconds_ignores_unfinished_rounds(self) -> None:
        base = utc_now() - timedelta(hours=5)
        goal = _running_goal(
            rounds=[
                _round(1, started=base, completed=base + timedelta(hours=1)),
                ExecutionRound(
                    round_number=2, started_at=utc_now(), completed_at=None
                ),
            ]
        )

        assert GoalService._active_seconds(goal) == pytest.approx(3600.0)


class TestSameCauseBreaker:
    def test_error_signature_normalizes_whitespace_and_case(self) -> None:
        signature = GoalService._error_signature(
            _round(1, error="  Same Endpoint 401  ")
        )

        assert signature == "same endpoint 401"
        assert GoalService._error_signature(_round(2)) == ""

    def test_repeated_error_streak_counts_tail(self) -> None:
        rounds = [
            _round(1, error="other"),
            _round(2, error="Same 401"),
            _round(3, error="same 401"),
            _round(4, error="SAME 401"),
        ]

        assert GoalService._repeated_error_streak(rounds) == 3

    def test_repeated_error_streak_breaks_on_different_cause(self) -> None:
        rounds = [
            _round(1, error="same 401"),
            _round(2, error="same 401"),
            _round(3, error="new reason"),
            _round(4, error="same 401"),
        ]

        assert GoalService._repeated_error_streak(rounds) == 1
        assert GoalService._repeated_error_streak([_round(1)]) == 0

    def test_first_task_error_picks_first_failure(self) -> None:
        results = [
            {"task_id": "t1", "status": "succeeded"},
            {"task_id": "t2", "status": "failed", "error": "boom"},
            {"task_id": "t3", "status": "failed", "error": "later"},
        ]

        assert GoalService._first_task_error(results) == "boom"
        assert GoalService._first_task_error([]) is None

    @pytest.mark.asyncio()
    async def test_loop_blocks_on_repeated_same_error(self, monkeypatch) -> None:
        """部分任务一直成功、但同因连败 3 轮 → same-error 熔断（非 no-progress）。"""
        notifications: List[Goal] = []
        monkeypatch.setattr(
            goal_service_mod,
            "push_goal_notification",
            lambda goal: notifications.append(goal),
        )
        goal = _running_goal()
        repo = FakeGoalRepo(goal)
        svc = _LoopService(
            repo,
            errors=["same 401", "same 401", "same 401", "same 401"],
            tasks_succeeded=1,
        )

        await svc._execute_loop(goal.id)

        assert svc.round_calls == 3
        assert repo.goal.status is GoalStatus.BLOCKED
        assert repo.goal.block_reason is not None
        assert repo.goal.block_reason["code"] == "same-error"
        assert notifications
        assert notifications[-1].status is GoalStatus.BLOCKED

    @pytest.mark.asyncio()
    async def test_run_single_round_blocks_early_on_same_error(
        self, monkeypatch
    ) -> None:
        notifications: List[Goal] = []
        monkeypatch.setattr(
            goal_service_mod,
            "push_goal_notification",
            lambda goal: notifications.append(goal),
        )
        goal = _running_goal(
            rounds=[_round(1, error="same 401"), _round(2, error="same 401")],
            current_round=2,
        )
        repo = FakeGoalRepo(goal)
        svc = _LoopService(repo, errors=["same 401"], tasks_succeeded=1)

        outcome = await svc.run_single_round(goal.id)

        assert outcome == "blocked"
        assert repo.goal.status is GoalStatus.BLOCKED
        assert repo.goal.block_reason is not None
        assert repo.goal.block_reason["code"] == "same-error"
        assert notifications
        assert notifications[-1].status is GoalStatus.BLOCKED


class TestAuditRoundVerifier:
    @pytest.mark.asyncio()
    async def test_audit_round_calls_verifier_and_records_verdict(
        self, monkeypatch
    ) -> None:
        """审计轮真正调用独立 verifier，并把判定写进本轮 llm_review。"""
        monkeypatch.setattr(goal_service_mod, "AUDIT_EVERY_ROUNDS", 1)
        verifier = MagicMock()
        verifier.verify = AsyncMock(
            return_value=VerifierVerdict(
                is_complete=False,
                confidence=0.9,
                reasoning="证据不足",
                source="llm",
            )
        )
        goal = _running_goal(budget=ExecutionBudget(max_rounds=1))
        repo = FakeGoalRepo(goal)
        svc = _LoopService(
            repo, errors=["same 401"], tasks_succeeded=1, verifier=verifier
        )

        await svc._execute_loop(goal.id)

        verifier.verify.assert_awaited_once()
        assert repo.goal.rounds
        recorded = repo.goal.rounds[-1].llm_review or ""
        assert "verifier/llm" in recorded
        assert "证据不足" in recorded

    @pytest.mark.asyncio()
    async def test_audit_round_failure_is_fail_open(self, monkeypatch) -> None:
        monkeypatch.setattr(goal_service_mod, "AUDIT_EVERY_ROUNDS", 1)
        verifier = MagicMock()
        verifier.verify = AsyncMock(side_effect=RuntimeError("verifier down"))
        goal = _running_goal(budget=ExecutionBudget(max_rounds=1))
        repo = FakeGoalRepo(goal)
        svc = _LoopService(
            repo, errors=["same 401"], tasks_succeeded=1, verifier=verifier
        )

        await svc._execute_loop(goal.id)

        verifier.verify.assert_awaited_once()
        assert repo.goal.status is GoalStatus.PAUSED
        assert svc.round_calls == 1
