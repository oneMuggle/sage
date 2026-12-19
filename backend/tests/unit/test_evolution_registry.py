"""EvolutionTaskRegistry 单元测试。

覆盖：
- register + get_schedule
- list_names
- create_all（含 enabled/disabled/needs_memory_manager）
- get_registry 单例
- _TaskEntry frozen
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from backend.scheduler.evolution import get_registry
from backend.scheduler.evolution_registry import (
    EvolutionTaskRegistry,
    _TaskEntry,
)


class TestTaskEntry:
    def test_frozen(self):
        entry = _TaskEntry(task_class=dict, schedule=("0", "3", "*"))
        with pytest.raises(AttributeError):
            entry.task_class = list  # type: ignore[misc]


class TestRegistry:
    def test_register_and_get_schedule(self):
        reg = EvolutionTaskRegistry()
        reg.register("test_task", dict, ("30", "2", "1"))
        assert reg.get_schedule("test_task") == ("30", "2", "1")

    def test_get_schedule_unknown_returns_none(self):
        reg = EvolutionTaskRegistry()
        assert reg.get_schedule("nonexistent") is None

    def test_list_names(self):
        reg = EvolutionTaskRegistry()
        reg.register("a", dict, ("0", "0", "*"))
        reg.register("b", dict, ("0", "0", "*"))
        assert sorted(reg.list_names()) == ["a", "b"]


class TestGetRegistry:
    def test_singleton(self):
        reg1 = get_registry()
        reg2 = get_registry()
        assert reg1 is reg2

    def test_default_tasks_registered(self):
        reg = get_registry()
        names = set(reg.list_names())
        expected = {
            "daily_summary",
            "memory_pruning",
            "preference_learning",
            "importance_reevaluation",
            "skill_consolidation",
            "memory_consolidation",
            "memory_reflection",
        }
        assert expected.issubset(names)

    def test_default_schedules_match_legacy(self):
        """注册表中的默认 schedule 必须与 _DEFAULT_SCHEDULE 一致。"""
        from backend.services._evolution_register import _DEFAULT_SCHEDULE

        reg = get_registry()
        for name, expected_schedule in _DEFAULT_SCHEDULE.items():
            assert reg.get_schedule(name) == expected_schedule, (
                f"{name}: registry={reg.get_schedule(name)} != legacy={expected_schedule}"
            )


class TestCreateAll:
    def test_create_all_returns_all_enabled(self):
        reg = EvolutionTaskRegistry()

        class FakeTask:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        reg.register("task_a", FakeTask, ("0", "0", "*"))
        reg.register("task_b", FakeTask, ("0", "0", "*"))

<<<<<<< HEAD
        with patch("backend.scheduler.evolution.get_database"):
=======
        with patch("backend.scheduler.evolution_registry.get_database"):
>>>>>>> origin/main
            tasks = reg.create_all({}, None)

        assert set(tasks.keys()) == {"task_a", "task_b"}

    def test_disabled_task_excluded(self):
        reg = EvolutionTaskRegistry()

        class FakeTask:
            def __init__(self, **kwargs):
                pass

        reg.register("task_a", FakeTask, ("0", "0", "*"))

<<<<<<< HEAD
        with patch("backend.scheduler.evolution.get_database"):
=======
        with patch("backend.scheduler.evolution_registry.get_database"):
>>>>>>> origin/main
            tasks = reg.create_all({"task_a": {"enabled": False}}, None)

        assert "task_a" not in tasks

    def test_needs_memory_manager_passes_mm(self):
        reg = EvolutionTaskRegistry()

        class FakeTask:
            def __init__(self, **kwargs):
                self.mm = kwargs.get("memory_manager")

        reg.register("task_a", FakeTask, ("0", "0", "*"), needs_memory_manager=True)

        mock_mm = MagicMock()
<<<<<<< HEAD
        with patch("backend.scheduler.evolution.get_database"):
            with patch("backend.memory.registry.get_memory_manager", return_value=mock_mm):
                tasks = reg.create_all({}, None)
=======
        with (
            patch("backend.scheduler.evolution_registry.get_database"),
            patch("backend.memory.registry.get_memory_manager", return_value=mock_mm),
        ):
            tasks = reg.create_all({}, None)
>>>>>>> origin/main

        assert tasks["task_a"].mm is mock_mm

    def test_takes_hooks_false_omits_hooks(self):
        reg = EvolutionTaskRegistry()

        class FakeTask:
            def __init__(self, **kwargs):
                self.has_hooks = "hooks" in kwargs

        reg.register("task_a", FakeTask, ("0", "0", "*"), takes_hooks=False)

<<<<<<< HEAD
        with patch("backend.scheduler.evolution.get_database"):
=======
        with patch("backend.scheduler.evolution_registry.get_database"):
>>>>>>> origin/main
            tasks = reg.create_all({}, hooks=MagicMock())

        assert tasks["task_a"].has_hooks is False
