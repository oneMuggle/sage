"""S10：occurrence 账本保留策略与 leader 周期维护作业。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from backend.services.occurrence_retention import (
    ENV_MAX_ROWS,
    ENV_PRUNE_INTERVAL_MINUTES,
    ENV_RETENTION_DAYS,
    PRUNE_JOB_ID,
    OccurrenceRetentionPolicy,
    load_policy,
)

pytestmark = pytest.mark.unit


# ---------- 策略加载 ----------


def test_load_policy_defaults_when_env_empty():
    assert load_policy({}) == OccurrenceRetentionPolicy()


def test_load_policy_reads_custom_values():
    policy = load_policy(
        {
            ENV_RETENTION_DAYS: "7",
            ENV_MAX_ROWS: "100",
            ENV_PRUNE_INTERVAL_MINUTES: "60",
        }
    )
    assert policy == OccurrenceRetentionPolicy(
        retention_days=7, max_terminal_rows=100, prune_interval_minutes=60
    )


@pytest.mark.parametrize("bad", ["abc", "0", "-5", "   "])
def test_load_policy_invalid_values_fall_back(bad):
    policy = load_policy(
        {
            ENV_RETENTION_DAYS: bad,
            ENV_MAX_ROWS: bad,
            ENV_PRUNE_INTERVAL_MINUTES: bad,
        }
    )
    assert policy == OccurrenceRetentionPolicy()


# ---------- 按条数清理 ----------


def _insert_occurrence(conn, run_id, status, ts):
    conn.execute(
        """
        INSERT INTO scheduled_occurrences
            (run_id, task_id, scheduled_at, status, attempt, error,
             created_at, updated_at, finished_at)
        VALUES (?, 'task-x', 0, ?, 0, NULL, ?, ?, ?)
        """,
        (run_id, status, ts, ts, ts),
    )


def test_prune_over_limit_keeps_latest_terminal_rows(setup_test_db):
    from backend.data.scheduled_occurrence_repository import (
        ScheduledOccurrenceRepository,
    )

    conn = setup_test_db.get_connection()
    for i in range(5):
        _insert_occurrence(
            conn, f"task-x:{i}", "completed", f"2026-12-0{i + 1}T00:00:00+00:00"
        )
    _insert_occurrence(conn, "task-x:run", "running", "2026-12-01T00:00:00+00:00")
    conn.commit()

    repo = ScheduledOccurrenceRepository(setup_test_db)
    assert repo.prune_over_limit(3) == 2
    counts = repo.counts_by_status()
    assert counts.get("completed") == 3
    assert counts.get("running") == 1  # 在飞行不受条数策略影响
    remaining = {row["run_id"] for row in repo.list_recent(limit=10)}
    assert {"task-x:2", "task-x:3", "task-x:4"} <= remaining
    assert "task-x:0" not in remaining
    assert "task-x:1" not in remaining


# ---------- 调度器接线 ----------


def test_service_constructor_prunes_expired_rows(setup_test_db, tmp_path):
    from backend.data.scheduled_occurrence_repository import (
        ScheduledOccurrenceRepository,
    )
    from backend.services.scheduler import SchedulerService

    conn = setup_test_db.get_connection()
    now = datetime.now(timezone.utc)  # noqa: UP017 — datetime.UTC 是 Py 3.11+
    old_ts = (now - timedelta(days=400)).isoformat()
    new_ts = (now - timedelta(days=1)).isoformat()
    _insert_occurrence(conn, "task-x:old", "completed", old_ts)
    _insert_occurrence(conn, "task-x:new", "completed", new_ts)
    conn.commit()

    SchedulerService(
        store_path=tmp_path / "scheduled_tasks.json",
        message_repo=MagicMock(),
        session_repo=MagicMock(),
        db=setup_test_db,
    )
    remaining = {
        row["run_id"]
        for row in ScheduledOccurrenceRepository(setup_test_db).list_recent(limit=10)
    }
    assert "task-x:old" not in remaining
    assert "task-x:new" in remaining


def test_start_registers_prune_job(setup_test_db, tmp_path):
    from backend.services.scheduler import SchedulerService

    svc = SchedulerService(
        store_path=tmp_path / "scheduled_tasks.json",
        message_repo=MagicMock(),
        session_repo=MagicMock(),
        db=setup_test_db,
        retention_policy=OccurrenceRetentionPolicy(prune_interval_minutes=60),
    )
    try:
        svc.start()
        job = svc._scheduler.get_job(PRUNE_JOB_ID)
        assert job is not None
        assert job.trigger.interval.total_seconds() == 3600
    finally:
        svc.shutdown()
