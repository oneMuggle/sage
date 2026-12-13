"""TEC M4.3 Run Ledger 测试。"""

from __future__ import annotations

import sqlite3

import pytest

from backend.data.migrations.v26_task_run_ledger import _v26_task_run_ledger
from backend.services.task_core import TaskKind, TaskState
from backend.services.task_core.run_ledger import (
    TaskRunLedger,
    TaskRunRecord,
    get_task_run_ledger,
    init_task_run_ledger,
)


class _FakeDB:
    """Minimal Database-like wrapper around in-memory sqlite3."""

    def __init__(self) -> None:
        self._conn = sqlite3.connect(":memory:")
        self._conn.row_factory = sqlite3.Row

    def get_connection(self) -> sqlite3.Connection:
        return self._conn

    def apply_migration(self) -> None:
        _v26_task_run_ledger(self._conn)


@pytest.fixture()
def ledger() -> TaskRunLedger:
    db = _FakeDB()
    db.apply_migration()
    return TaskRunLedger(db)


class TestTaskRunRecord:
    def test_state_enum_property(self) -> None:
        rec = TaskRunRecord(
            id="r1",
            task_kind="goal",
            task_name="t",
            state="running",
            started_at=1000,
            ended_at=None,
            tokens_used=None,
            seconds_used=None,
            error=None,
            session_id=None,
            created_at=999,
        )
        assert rec.state_enum == TaskState.RUNNING
        assert rec.kind_enum == TaskKind.GOAL

    def test_frozen(self) -> None:
        rec = TaskRunRecord(
            id="r1",
            task_kind="goal",
            task_name="t",
            state="running",
            started_at=1000,
            ended_at=None,
            tokens_used=None,
            seconds_used=None,
            error=None,
            session_id=None,
            created_at=999,
        )
        with pytest.raises(AttributeError):
            rec.state = "completed"  # type: ignore[misc]


class TestTaskRunLedgerBegin:
    def test_begin_returns_run_id(self, ledger: TaskRunLedger) -> None:
        run_id = ledger.begin(TaskKind.GOAL, "test_goal")
        assert isinstance(run_id, str)
        assert len(run_id) == 36  # UUID format

    def test_begin_sets_running_state(self, ledger: TaskRunLedger) -> None:
        run_id = ledger.begin(TaskKind.EVOLUTION, "daily_summary")
        rec = ledger.get(run_id)
        assert rec is not None
        assert rec.state == "running"
        assert rec.task_kind == "evolution"
        assert rec.task_name == "daily_summary"
        assert rec.started_at is not None
        assert rec.ended_at is None

    def test_begin_with_session_id(self, ledger: TaskRunLedger) -> None:
        run_id = ledger.begin(
            TaskKind.GOAL, "test", session_id="sess-abc"
        )
        rec = ledger.get(run_id)
        assert rec is not None
        assert rec.session_id == "sess-abc"

    def test_begin_with_explicit_timestamp(self, ledger: TaskRunLedger) -> None:
        run_id = ledger.begin(
            TaskKind.GOAL, "test", started_at=1701234567890
        )
        rec = ledger.get(run_id)
        assert rec is not None
        assert rec.started_at == 1701234567890


class TestTaskRunLedgerFinish:
    def test_finish_completed(self, ledger: TaskRunLedger) -> None:
        run_id = ledger.begin(TaskKind.GOAL, "test")
        ok = ledger.finish(run_id, TaskState.COMPLETED, tokens_used=500)
        assert ok is True
        rec = ledger.get(run_id)
        assert rec is not None
        assert rec.state == "completed"
        assert rec.tokens_used == 500
        assert rec.ended_at is not None

    def test_finish_cancelled(self, ledger: TaskRunLedger) -> None:
        run_id = ledger.begin(TaskKind.REMINDER, "rem")
        ok = ledger.finish(run_id, TaskState.CANCELLED)
        assert ok is True
        rec = ledger.get(run_id)
        assert rec is not None
        assert rec.state == "cancelled"

    def test_finish_non_terminal_raises(self, ledger: TaskRunLedger) -> None:
        run_id = ledger.begin(TaskKind.GOAL, "test")
        with pytest.raises(ValueError, match="terminal"):
            ledger.finish(run_id, TaskState.RUNNING)

    def test_finish_already_terminal_returns_false(
        self, ledger: TaskRunLedger
    ) -> None:
        run_id = ledger.begin(TaskKind.GOAL, "test")
        ledger.finish(run_id, TaskState.COMPLETED)
        ok = ledger.finish(run_id, TaskState.FAILED)
        assert ok is False

    def test_finish_unknown_id_returns_false(self, ledger: TaskRunLedger) -> None:
        ok = ledger.finish("nonexistent-id", TaskState.COMPLETED)
        assert ok is False


class TestTaskRunLedgerFail:
    def test_fail_records_error(self, ledger: TaskRunLedger) -> None:
        run_id = ledger.begin(TaskKind.GOAL, "test")
        ok = ledger.fail(run_id, "something broke")
        assert ok is True
        rec = ledger.get(run_id)
        assert rec is not None
        assert rec.state == "failed"
        assert rec.error == "something broke"

    def test_fail_already_terminal_returns_false(
        self, ledger: TaskRunLedger
    ) -> None:
        run_id = ledger.begin(TaskKind.GOAL, "test")
        ledger.fail(run_id, "err1")
        ok = ledger.fail(run_id, "err2")
        assert ok is False

    def test_fail_unknown_id_returns_false(self, ledger: TaskRunLedger) -> None:
        ok = ledger.fail("nonexistent-id", "err")
        assert ok is False


class TestTaskRunLedgerListRecent:
    def test_list_recent_returns_records(self, ledger: TaskRunLedger) -> None:
        ledger.begin(TaskKind.GOAL, "g1")
        ledger.begin(TaskKind.EVOLUTION, "e1")
        records = ledger.list_recent()
        assert len(records) == 2

    def test_list_recent_filters_by_kind(self, ledger: TaskRunLedger) -> None:
        ledger.begin(TaskKind.GOAL, "g1")
        ledger.begin(TaskKind.EVOLUTION, "e1")
        records = ledger.list_recent(task_kind=TaskKind.GOAL)
        assert len(records) == 1
        assert records[0].task_kind == "goal"

    def test_list_recent_filters_by_state(self, ledger: TaskRunLedger) -> None:
        r1 = ledger.begin(TaskKind.GOAL, "g1")
        ledger.begin(TaskKind.GOAL, "g2")
        ledger.finish(r1, TaskState.COMPLETED)
        records = ledger.list_recent(state=TaskState.COMPLETED)
        assert len(records) == 1
        assert records[0].id == r1

    def test_list_recent_limit(self, ledger: TaskRunLedger) -> None:
        for i in range(5):
            ledger.begin(TaskKind.SCHEDULED, f"task_{i}")
        records = ledger.list_recent(limit=3)
        assert len(records) == 3

    def test_list_recent_empty(self, ledger: TaskRunLedger) -> None:
        records = ledger.list_recent()
        assert records == []


class TestTaskRunLedgerGet:
    def test_get_nonexistent_returns_none(self, ledger: TaskRunLedger) -> None:
        assert ledger.get("nonexistent") is None


class TestSingleton:
    def test_init_and_get(self) -> None:
        db = _FakeDB()
        db.apply_migration()
        result = init_task_run_ledger(db)
        assert isinstance(result, TaskRunLedger)
        assert get_task_run_ledger() is result
