"""目标页闲时条件加固回归。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from concurrent.futures import Future
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.api.chat_stream_registry import StreamRegistry
from backend.data.migrations.v48_goal_conditional_condition_backfill import (
    _v48_goal_conditional_condition_backfill,
)
from backend.domain.autonomous_goals import (
    Goal,
    GoalReasonCode,
    GoalStatus,
)
from backend.domain.execution_conditions import (
    TriggerMode,
    idle_condition,
    manual_condition,
)
from backend.services import resource_monitor
from backend.services.goal_service import (
    GoalConcurrencyLimitError,
    GoalService,
)
from backend.services.task_recovery import get_active_goal_ids


@pytest.mark.asyncio()
async def test_conditional_goal_rejects_empty_conditions():
    service = GoalService()
    with pytest.raises(ValueError, match="at least one execution condition"):
        await service.create_goal(
            "idle",
            "desc",
            trigger_mode=TriggerMode.CONDITIONAL,
            execution_conditions=[],
        )


@pytest.mark.asyncio()
async def test_goal_loop_conditions_pass_exclude_self_and_manual_bypasses():
    evaluator = MagicMock()
    evaluator.evaluate_all_async = AsyncMock(return_value=False)
    service = GoalService(condition_evaluator=evaluator)
    goal = Goal(
        id="goal-self",
        name="idle",
        description="desc",
        trigger_mode=TriggerMode.CONDITIONAL,
        execution_conditions=[idle_condition(15)],
    )

    assert await service._conditions_allow_continuation(goal) is False
    evaluator.evaluate_all_async.assert_awaited_once_with(
        goal.execution_conditions,
        exclude_goal_id="goal-self",
    )

    goal.execution_conditions = [idle_condition(15), manual_condition()]
    assert await service._conditions_allow_continuation(goal) is True


@pytest.mark.asyncio()
async def test_goal_loop_returns_to_pending_when_condition_becomes_false(
    monkeypatch,
):
    class _AlwaysOpenWindow:
        def should_execute_now(self, goal):
            return True

    service = GoalService(time_window_manager=_AlwaysOpenWindow())
    monkeypatch.setattr(
        "backend.services.goal_service.get_active_goal_ids", lambda: set()
    )
    goal = await service.create_goal(
        "idle",
        "desc",
        trigger_mode=TriggerMode.CONDITIONAL,
        execution_conditions=[idle_condition(15)],
    )
    service._conditions_allow_continuation = AsyncMock(return_value=False)

    await service.start_execution(goal.id)
    fresh = None
    for _ in range(100):
        fresh = await service.get_goal(goal.id)
        if fresh is not None and fresh.status is GoalStatus.PENDING:
            break
        await asyncio.sleep(0.02)

    assert fresh is not None
    assert fresh.status is GoalStatus.PENDING
    assert fresh.status_reason is not None
    assert fresh.status_reason["code"] == GoalReasonCode.CONDITION_UNMET
    for _ in range(100):
        if goal.id not in get_active_goal_ids():
            break
        await asyncio.sleep(0.02)
    assert goal.id not in get_active_goal_ids()


@pytest.mark.asyncio()
async def test_goal_concurrency_limit():
    service = GoalService()
    goals = [
        await service.create_goal("g%d" % index, "desc")
        for index in range(3)
    ]
    for goal in goals[:2]:
        goal.status = GoalStatus.RUNNING
        service.goal_repo.update(goal)

    with pytest.raises(GoalConcurrencyLimitError):
        await service.start_execution(goals[2].id)


def test_active_goal_ids_prunes_completed_tasks(monkeypatch):
    from backend.services import task_recovery

    done = Future()
    done.set_result(None)
    monkeypatch.setattr(
        task_recovery, "_active_loop_tasks", {"stale-goal": done}
    )

    assert task_recovery.get_active_goal_ids() == set()
    assert task_recovery._active_loop_tasks == {}


def test_stream_registry_has_active_skips_suspended_and_terminal():
    registry = StreamRegistry()

    async def setup():
        await registry.create("stream-1", session_id="s1")
        assert registry.has_active() is True
        registry.get("stream-1").suspended = True
        assert registry.has_active() is False
        registry.get("stream-1").suspended = False
        registry.get("stream-1").status = "done"
        assert registry.has_active() is False

    asyncio.run(setup())


def test_resource_gate_blocks_when_psutil_unavailable(monkeypatch):
    monkeypatch.setattr(resource_monitor, "_psutil", None)
    monkeypatch.setattr(resource_monitor, "_psutil_checked", True)

    snapshot = resource_monitor.resource_snapshot()
    assert snapshot["available"] is False
    assert resource_monitor.is_resource_available() is False


def test_migration_backfills_only_empty_conditional_goal():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE autonomous_goals ("
        "id TEXT PRIMARY KEY, time_window TEXT, trigger_mode TEXT, "
        "execution_conditions TEXT)"
    )
    conn.execute(
        "INSERT INTO autonomous_goals VALUES (?, ?, ?, ?)",
        (
            "empty",
            json.dumps({"off_peak_start": "23:00", "off_peak_end": "05:00"}),
            "conditional",
            "[]",
        ),
    )
    conn.execute(
        "INSERT INTO autonomous_goals VALUES (?, ?, ?, ?)",
        (
            "explicit",
            json.dumps({}),
            "conditional",
            json.dumps([manual_condition().to_dict()]),
        ),
    )

    _v48_goal_conditional_condition_backfill(conn)
    first = json.loads(
        conn.execute(
            "SELECT execution_conditions FROM autonomous_goals WHERE id='empty'"
        ).fetchone()[0]
    )
    assert [item["type"] for item in first] == ["idle", "time_window"]
    assert first[1]["params"]["start"] == "23:00"
    assert first[1]["params"]["end"] == "05:00"
    assert GoalReasonCode.CONDITION_UNMET == "condition-unmet"

    explicit = conn.execute(
        "SELECT execution_conditions FROM autonomous_goals WHERE id='explicit'"
    ).fetchone()[0]
    assert json.loads(explicit) == [manual_condition().to_dict()]

    _v48_goal_conditional_condition_backfill(conn)
    assert json.loads(
        conn.execute(
            "SELECT execution_conditions FROM autonomous_goals WHERE id='empty'"
        ).fetchone()[0]
    ) == first
