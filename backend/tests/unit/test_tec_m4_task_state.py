"""TEC M4.2 统一 TaskState 枚举测试。"""

from __future__ import annotations

from backend.services.task_core import TaskKind, TaskSpec, TaskState


class TestTaskState:
    def test_values_match_goal_status(self) -> None:
        """TaskState 值与 GoalStatus 一致（向后兼容）。"""
        assert TaskState.PENDING.value == "pending"
        assert TaskState.RUNNING.value == "running"
        assert TaskState.COMPLETED.value == "completed"
        assert TaskState.FAILED.value == "failed"
        assert TaskState.CANCELLED.value == "cancelled"

    def test_terminal_states(self) -> None:
        assert TaskState.COMPLETED.is_terminal is True
        assert TaskState.FAILED.is_terminal is True
        assert TaskState.CANCELLED.is_terminal is True

    def test_non_terminal_states(self) -> None:
        assert TaskState.PENDING.is_terminal is False
        assert TaskState.RUNNING.is_terminal is False

    def test_str_enum_compatible(self) -> None:
        """TaskState 是 str 枚举，可直接与字符串比较。"""
        assert TaskState.PENDING == "pending"
        assert f"status={TaskState.RUNNING}" == "status=running"


class TestTaskKind:
    def test_all_kinds_defined(self) -> None:
        assert TaskKind.GOAL.value == "goal"
        assert TaskKind.EVOLUTION.value == "evolution"
        assert TaskKind.REMINDER.value == "reminder"
        assert TaskKind.HEALTH_CHECK.value == "health_check"
        assert TaskKind.SCHEDULED.value == "scheduled"


class TestTaskSpec:
    def test_frozen(self) -> None:
        import pytest

        spec = TaskSpec(kind=TaskKind.GOAL, name="test")
        with pytest.raises(AttributeError):
            spec.name = "changed"  # type: ignore[misc]

    def test_defaults(self) -> None:
        spec = TaskSpec(kind=TaskKind.EVOLUTION, name="daily_summary")
        assert spec.budget_tokens is None
        assert spec.budget_seconds is None
        assert spec.params == {}
        assert spec.idempotency_key is None

    def test_with_budget(self) -> None:
        spec = TaskSpec(
            kind=TaskKind.GOAL,
            name="test",
            budget_tokens=10000,
            budget_seconds=300.0,
        )
        assert spec.budget_tokens == 10000
        assert spec.budget_seconds == 300.0
