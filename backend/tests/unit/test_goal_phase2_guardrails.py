"""Phase 2 GOAL 护栏：无进展熔断、审计轮、预算暂停通知、blocked/paused 通知。"""

from __future__ import annotations

from typing import Any, List, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.data.goal_repository import GoalRepository
from backend.domain.autonomous_goals import (
    ExecutionBudget,
    ExecutionRound,
    Goal,
    GoalStatus,
)
from backend.services import goal_service as goal_service_mod, notification_outbox
from backend.services.checkpoint_manager import CheckpointReport
from backend.services.goal_continuation_driver import GoalContinuationDriver
from backend.services.goal_service import GoalService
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


def _report() -> CheckpointReport:
    return CheckpointReport(
        total=0, passed=0, failed=0, pending=0, results=[], progress_percentage=0.0
    )


class _AlwaysWindow:
    def should_execute_now(self, goal: Goal, now: Any = None) -> bool:
        return True

    def get_next_execution_time(self, goal: Goal) -> Any:
        return utc_now()


class _LoopService(GoalService):
    def __init__(self, repo: FakeGoalRepo) -> None:
        super().__init__(
            goal_repository=repo,
            checkpoint_manager=MagicMock(),
            time_window_manager=_AlwaysWindow(),
            verifier=MagicMock(),
        )
        self.checkpoint_mgr.verify_all = AsyncMock(return_value=_report())
        self.round_calls = 0

    async def execute_round(self, goal_id: str) -> ExecutionRound:
        self.round_calls += 1
        now = utc_now()
        return ExecutionRound(
            round_number=self.round_calls,
            started_at=now,
            completed_at=now,
            tasks_executed=1,
            tasks_succeeded=0,
        )

    async def _review_completion(self, goal: Goal, report: CheckpointReport) -> bool:
        return False


def _running_goal(**overrides: Any) -> Goal:
    base: dict = {
        "id": "goal-p2",
        "name": "护栏目标",
        "description": "d",
        "status": GoalStatus.RUNNING,
        "budget": ExecutionBudget(max_rounds=10),
    }
    base.update(overrides)
    return Goal(**base)


class TestNoProgressBreaker:
    @pytest.mark.asyncio()
    async def test_no_progress_auto_blocks_and_notifies(self, monkeypatch) -> None:
        monkeypatch.setattr(goal_service_mod, "NO_PROGRESS_BLOCK_THRESHOLD", 1)
        notifications: List[Goal] = []
        monkeypatch.setattr(
            goal_service_mod,
            "push_goal_notification",
            lambda goal: notifications.append(goal),
        )
        goal = _running_goal()
        repo = FakeGoalRepo(goal)
        svc = _LoopService(repo)

        await svc._execute_loop(goal.id)

        assert svc.round_calls == 1
        assert repo.goal.status is GoalStatus.BLOCKED
        assert repo.goal.block_reason is not None
        assert repo.goal.block_reason["code"] == "no-progress"
        assert notifications
        assert notifications[-1].status is GoalStatus.BLOCKED

    def test_progress_resets_streak(self) -> None:
        now = utc_now()
        no_progress = ExecutionRound(
            round_number=1, started_at=now, completed_at=now, tasks_succeeded=0
        )
        progressed = ExecutionRound(
            round_number=2, started_at=now, completed_at=now, tasks_succeeded=1
        )

        assert GoalService._next_no_progress_streak(0, no_progress, 0, 0) == 1
        assert GoalService._next_no_progress_streak(2, no_progress, 0, 0) == 3
        assert GoalService._next_no_progress_streak(2, no_progress, 0, 5) == 0
        assert GoalService._next_no_progress_streak(2, progressed, 0, 0) == 0


class TestBudgetPauseNotification:
    @pytest.mark.asyncio()
    async def test_manual_loop_budget_exhaustion_notifies_paused(
        self, monkeypatch
    ) -> None:
        notifications: List[Goal] = []
        monkeypatch.setattr(
            goal_service_mod,
            "push_goal_notification",
            lambda goal: notifications.append(goal),
        )
        goal = _running_goal(budget=ExecutionBudget(max_rounds=0))
        repo = FakeGoalRepo(goal)
        svc = _LoopService(repo)

        await svc._execute_loop(goal.id)

        assert repo.goal.status is GoalStatus.PAUSED
        assert notifications
        assert notifications[-1].status is GoalStatus.PAUSED

    @pytest.mark.asyncio()
    async def test_single_round_budget_pause_notifies(self, monkeypatch) -> None:
        notifications: List[Goal] = []
        monkeypatch.setattr(
            goal_service_mod,
            "push_goal_notification",
            lambda goal: notifications.append(goal),
        )
        goal = _running_goal(budget=ExecutionBudget(max_rounds=0))
        repo = FakeGoalRepo(goal)
        svc = _LoopService(repo)

        outcome = await svc.run_single_round(goal.id)

        assert outcome == "paused"
        assert repo.goal.status is GoalStatus.PAUSED
        assert notifications
        assert notifications[-1].status is GoalStatus.PAUSED


class TestPeriodicAudit:
    def test_audit_text_only_on_every_fifth_round(self) -> None:
        goal = Goal(id="g-a", name="n", description="目标描述")

        text, audit = GoalService._round_request_text(goal, 4)
        assert audit is False
        assert text == "目标描述"

        text, audit = GoalService._round_request_text(goal, 5)
        assert audit is True
        assert "终态审计" in text
        assert text.startswith("目标描述")


class TestGoalNotifications:
    def test_blocked_and_paused_notifications(self) -> None:
        notification_outbox.drain_outbox()
        blocked = Goal(
            id="g-blocked",
            name="阻塞目标",
            description="",
            status=GoalStatus.BLOCKED,
        )
        blocked.last_error = "卡住"
        paused = Goal(
            id="g-paused",
            name="暂停目标",
            description="",
            status=GoalStatus.PAUSED,
        )
        paused.last_error = "预算耗尽"

        notification_outbox.push_goal_notification(blocked)
        notification_outbox.push_goal_notification(paused)

        items = {it["goal_id"]: it for it in notification_outbox.drain_outbox()}
        assert items["g-blocked"]["status"] == "blocked"
        assert "⏸" in items["g-blocked"]["title"]
        assert items["g-paused"]["status"] == "paused"
        assert "⏸" in items["g-paused"]["title"]

    def test_driver_marks_goal_blocked(self) -> None:
        repo = GoalRepository()
        goal = Goal(
            id="g-driver-block",
            name="驱动目标",
            description="",
            status=GoalStatus.RUNNING,
        )
        repo.create(goal)
        notification_outbox.drain_outbox()

        GoalContinuationDriver._mark_goal_blocked(goal.id, 3)

        reloaded = repo.get(goal.id)
        assert reloaded is not None
        assert reloaded.status is GoalStatus.BLOCKED
        assert reloaded.block_reason is not None
        assert reloaded.block_reason["code"] == "no-progress"
        items = [
            it
            for it in notification_outbox.drain_outbox()
            if it.get("goal_id") == goal.id
        ]
        assert items
        assert items[0]["status"] == "blocked"
