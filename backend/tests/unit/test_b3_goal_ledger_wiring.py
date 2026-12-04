"""B3 批次：GOAL 路径 TaskRunLedger 接线测试。

覆盖三组行为：

1. ``TestGoalRoundLedgerWiring`` — ``execute_round()`` 成功 → COMPLETED 行；
   异常 → FAILED 行；ledger 故障不阻断 round。
2. ``TestGoalRoundMetrics`` — ``tokens_used`` / ``seconds_used`` / ``session_id``
   正确透传到 ledger。
3. ``TestGoalBridgeHelpers`` — bridge helper 在 ledger=None / run_id=None 时
   静默降级。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.domain.autonomous_goals import (
    DegradationLevel,
    ExecutionRound,
    Goal,
    GoalStatus,
)
from backend.services.goal_ledger_bridge import (
    bridge_begin_round,
    bridge_finish_round,
)
from backend.services.task_core import TaskKind, TaskState, run_ledger as run_ledger_mod
from backend.services.task_core.run_ledger import TaskRunRecord

pytestmark = pytest.mark.unit


# ---------- fixtures / helpers ----------


@pytest.fixture()
def ledger(setup_test_db):
    """把进程级 ledger 单例绑定到当前测试库，并在结束时还原。"""
    previous = run_ledger_mod.get_task_run_ledger()
    instance = run_ledger_mod.init_task_run_ledger(setup_test_db)
    yield instance
    run_ledger_mod._global_ledger = previous


def _make_goal(
    goal_id: str = "goal_test123",
    name: str = "test goal",
    session_id: Optional[str] = "sess-abc",
    current_round: int = 0,
) -> Goal:
    """构造最小 Goal 桩，只保留 execute_round 用到的字段。"""
    return Goal(
        id=goal_id,
        name=name,
        description="Test goal description",
        status=GoalStatus.RUNNING,
        session_id=session_id,
        current_round=current_round,
        degradation_level=DegradationLevel.NONE,
    )


def _rows(ledger: Any, **kwargs: Any) -> list[TaskRunRecord]:
    return ledger.list_recent(limit=100, **kwargs)


# ---------- 1. execute_round 接线 ----------


class TestGoalRoundLedgerWiring:
    """execute_round 在 ledger 写 begin/finish-fail 对。"""

    @pytest.mark.asyncio()
    async def test_success_writes_completed_row(
        self, ledger: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        goal = _make_goal()
        goal_repo = MagicMock()
        goal_repo.get.return_value = goal

        # Mock Planner → 返回空任务列表（最快路径）
        mock_plan = MagicMock()
        mock_plan.tasks = []
        mock_plan.reasoning = "test reasoning"

        mock_planner_cls = MagicMock()
        mock_planner_cls.return_value.decompose_request = AsyncMock(return_value=mock_plan)
        monkeypatch.setattr(
            "backend.orchestration.planner.Planner", mock_planner_cls
        )

        # Mock UsageTracker → 0 token 消耗
        mock_tracker = MagicMock()
        mock_tracker.session_usage_since.return_value = 0
        monkeypatch.setattr(
            "backend.services.usage_tracker.UsageTracker",
            lambda: mock_tracker,
        )

        # Mock get_database → 临时目录
        import tempfile
        from pathlib import Path

        tmp = tempfile.mkdtemp()
        mock_db = MagicMock()
        mock_db.db_path = str(Path(tmp) / "test.db")
        monkeypatch.setattr(
            "backend.data.database.get_database", lambda: mock_db
        )

        from backend.services.goal_service import GoalService

        svc = GoalService(goal_repository=goal_repo)
        result = await svc.execute_round("goal_test123")

        # 验证 ledger 有 COMPLETED 行
        rows = _rows(ledger, task_kind=TaskKind.GOAL)
        assert len(rows) == 1
        assert rows[0].state == TaskState.COMPLETED.value
        assert rows[0].task_name == "test goal"
        assert rows[0].session_id == "sess-abc"
        assert result.error_message is None

    @pytest.mark.asyncio()
    async def test_failure_writes_failed_row(
        self, ledger: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        goal = _make_goal()
        goal_repo = MagicMock()
        goal_repo.get.return_value = goal

        # Mock Planner → 抛异常
        mock_planner_cls = MagicMock()
        mock_planner_cls.return_value.decompose_request = AsyncMock(
            side_effect=RuntimeError("planner boom")
        )
        monkeypatch.setattr(
            "backend.orchestration.planner.Planner", mock_planner_cls
        )

        # Mock UsageTracker
        mock_tracker = MagicMock()
        mock_tracker.session_usage_since.return_value = 0
        monkeypatch.setattr(
            "backend.services.usage_tracker.UsageTracker",
            lambda: mock_tracker,
        )

        # Mock get_database
        import tempfile
        from pathlib import Path

        tmp = tempfile.mkdtemp()
        mock_db = MagicMock()
        mock_db.db_path = str(Path(tmp) / "test.db")
        monkeypatch.setattr(
            "backend.data.database.get_database", lambda: mock_db
        )

        from backend.services.goal_service import GoalService

        svc = GoalService(goal_repository=goal_repo)
        result = await svc.execute_round("goal_test123")

        # 验证 ledger 有 FAILED 行
        rows = _rows(ledger, task_kind=TaskKind.GOAL)
        assert len(rows) == 1
        assert rows[0].state == TaskState.FAILED.value
        assert "planner boom" in rows[0].error
        assert result.error_message is not None
        assert "planner boom" in result.error_message

    @pytest.mark.asyncio()
    async def test_ledger_failure_does_not_block_round(
        self, ledger: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        goal = _make_goal()
        goal_repo = MagicMock()
        goal_repo.get.return_value = goal

        # Mock Planner → 正常返回
        mock_plan = MagicMock()
        mock_plan.tasks = []
        mock_plan.reasoning = "ok"
        mock_planner_cls = MagicMock()
        mock_planner_cls.return_value.decompose_request = AsyncMock(return_value=mock_plan)
        monkeypatch.setattr(
            "backend.orchestration.planner.Planner", mock_planner_cls
        )

        # Mock UsageTracker
        mock_tracker = MagicMock()
        mock_tracker.session_usage_since.return_value = 0
        monkeypatch.setattr(
            "backend.services.usage_tracker.UsageTracker",
            lambda: mock_tracker,
        )

        # Mock get_database
        import tempfile
        from pathlib import Path

        tmp = tempfile.mkdtemp()
        mock_db = MagicMock()
        mock_db.db_path = str(Path(tmp) / "test.db")
        monkeypatch.setattr(
            "backend.data.database.get_database", lambda: mock_db
        )

        # 让 ledger.begin 抛异常
        monkeypatch.setattr(
            ledger, "begin", MagicMock(side_effect=RuntimeError("ledger down"))
        )

        from backend.services.goal_service import GoalService

        svc = GoalService(goal_repository=goal_repo)
        result = await svc.execute_round("goal_test123")

        # 执行应成功完成，ledger 行因 begin 失败而为空
        assert result.error_message is None
        assert result.tasks_executed == 0
        assert _rows(ledger) == []


# ---------- 2. 指标透传 ----------


class TestGoalRoundMetrics:
    """tokens_used / seconds_used / session_id 正确传到 ledger。"""

    @pytest.mark.asyncio()
    async def test_metrics_pass_through(
        self, ledger: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        goal = _make_goal(session_id="sess-metrics")
        goal_repo = MagicMock()
        goal_repo.get.return_value = goal

        mock_plan = MagicMock()
        mock_plan.tasks = []
        mock_plan.reasoning = "metrics test"
        mock_planner_cls = MagicMock()
        mock_planner_cls.return_value.decompose_request = AsyncMock(return_value=mock_plan)
        monkeypatch.setattr(
            "backend.orchestration.planner.Planner", mock_planner_cls
        )

        # Mock UsageTracker → 模拟 500 token 消耗
        mock_tracker = MagicMock()
        mock_tracker.session_usage_since.side_effect = [0, 500]
        monkeypatch.setattr(
            "backend.services.usage_tracker.UsageTracker",
            lambda: mock_tracker,
        )

        import tempfile
        from pathlib import Path

        tmp = tempfile.mkdtemp()
        mock_db = MagicMock()
        mock_db.db_path = str(Path(tmp) / "test.db")
        monkeypatch.setattr(
            "backend.data.database.get_database", lambda: mock_db
        )

        from backend.services.goal_service import GoalService

        svc = GoalService(goal_repository=goal_repo)
        result = await svc.execute_round("goal_test123")

        rows = _rows(ledger, task_kind=TaskKind.GOAL)
        assert len(rows) == 1
        assert rows[0].tokens_used == 500
        assert rows[0].session_id == "sess-metrics"
        assert rows[0].seconds_used is not None
        assert rows[0].seconds_used >= 0
        assert result.tokens_used == 500


# ---------- 3. bridge helper 降级 ----------


class TestGoalBridgeHelpers:
    """bridge helper 在 ledger 不可用时静默降级。"""

    def test_begin_round_returns_none_when_ledger_is_none(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            run_ledger_mod, "get_task_run_ledger", lambda: None
        )

        result = bridge_begin_round("goal_1", "test", "sess-1")

        assert result is None

    def test_finish_round_noop_when_run_id_is_none(self) -> None:
        # 不应抛异常
        bridge_finish_round(
            None, error=None, tokens_used=100, seconds_used=1.5
        )

    def test_finish_round_noop_when_ledger_is_none(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            run_ledger_mod, "get_task_run_ledger", lambda: None
        )

        # 不应抛异常
        bridge_finish_round(
            "run-123", error=None, tokens_used=100, seconds_used=1.5
        )

    def test_begin_round_returns_run_id_when_ledger_available(
        self, ledger: Any
    ) -> None:
        run_id = bridge_begin_round("goal_1", "test", "sess-1")

        assert run_id is not None
        rows = _rows(ledger, task_kind=TaskKind.GOAL)
        assert len(rows) == 1
        assert rows[0].state == "running"

    def test_finish_round_writes_completed_when_no_error(
        self, ledger: Any
    ) -> None:
        run_id = bridge_begin_round("goal_1", "test", "sess-1")

        bridge_finish_round(
            run_id, error=None, tokens_used=200, seconds_used=2.5
        )

        rows = _rows(ledger, task_kind=TaskKind.GOAL)
        assert len(rows) == 1
        assert rows[0].state == TaskState.COMPLETED.value
        assert rows[0].tokens_used == 200
        assert rows[0].seconds_used == pytest.approx(2.5)

    def test_finish_round_writes_failed_when_error(
        self, ledger: Any
    ) -> None:
        run_id = bridge_begin_round("goal_1", "test", "sess-1")

        bridge_finish_round(
            run_id, error="something broke", tokens_used=50, seconds_used=0.5
        )

        rows = _rows(ledger, task_kind=TaskKind.GOAL)
        assert len(rows) == 1
        assert rows[0].state == TaskState.FAILED.value
        assert rows[0].error == "something broke"
