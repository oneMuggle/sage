"""PipelineStateRepository SQLite 持久化测试。"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from backend.data.database import Database
from backend.research_pipeline.checkpoints import (
    confirm_stage_checkpoint,
    find_current_checkpoint,
    init_pipeline,
    skip_stage_checkpoint,
)
from backend.research_pipeline.models import (
    CheckpointStatus,
    PipelineStage,
)
from backend.research_pipeline.store import PipelineStateRepository, SqliteStateStore


@pytest.fixture()
def db():
    with tempfile.TemporaryDirectory() as tmpdir:
        database = Database(str(Path(tmpdir) / "test.db"))
        database.init_db()
        try:
            yield database
        finally:
            database.close()


@pytest.fixture()
def repo(db):
    repository = PipelineStateRepository(db)
    repository.ensure_schema()
    return repository


def test_get_missing_returns_none(repo):
    assert repo.get("p-missing") is None


def test_save_and_get_roundtrip(repo):
    state = init_pipeline("p1")
    cp = find_current_checkpoint(state)
    assert cp is not None
    state = confirm_stage_checkpoint(state, cp.id, note="brief 已确认")
    repo.save(state)

    loaded = repo.get("p1")
    assert loaded is not None
    assert loaded == state
    assert loaded.checkpoints[0].note == "brief 已确认"
    assert loaded.checkpoints[0].status == CheckpointStatus.CONFIRMED


def test_save_twice_updates_status_without_losing_history(repo):
    state = init_pipeline("p1")
    repo.save(state)

    cp = find_current_checkpoint(state)
    assert cp is not None
    confirmed = confirm_stage_checkpoint(state, cp.id)
    repo.save(confirmed)

    loaded = repo.get("p1")
    assert loaded is not None
    assert len(loaded.checkpoints) == 1
    assert loaded.checkpoints[0].status == CheckpointStatus.CONFIRMED


def test_persists_across_database_instances(tmp_path):
    path = str(tmp_path / "persist.db")

    db1 = Database(path)
    db1.init_db()
    try:
        repo1 = PipelineStateRepository(db1)
        repo1.ensure_schema()
        repo1.save(init_pipeline("p1"))
    finally:
        db1.close()

    db2 = Database(path)
    db2.init_db()
    try:
        repo2 = PipelineStateRepository(db2)
        repo2.ensure_schema()
        loaded = repo2.get("p1")
        assert loaded is not None
        assert loaded.project_id == "p1"
        assert loaded.current_stage == PipelineStage.IDEATION
        assert len(loaded.checkpoints) == 1
    finally:
        db2.close()


def test_invalid_checkpoint_rows_are_skipped(repo, db):
    state = init_pipeline("p1")
    repo.save(state)

    conn = db.get_connection()
    conn.execute(
        """INSERT INTO research_pipeline_checkpoints
           (id, project_id, stage, status, created_at, revision_round)
           VALUES (?, ?, ?, ?, ?, ?)""",
        ("bogus-cp", "p1", "not_a_stage", "pending", "2026-12-04T00:00:00+00:00", 0),
    )
    conn.commit()

    loaded = repo.get("p1")
    assert loaded is not None
    assert [cp.id for cp in loaded.checkpoints] == [state.checkpoints[0].id]


def test_skip_reason_persists(repo):
    state = init_pipeline("p1")
    cp = find_current_checkpoint(state)
    assert cp is not None
    skipped = skip_stage_checkpoint(state, cp.id, reason="方向已由导师指定")
    repo.save(skipped)

    loaded = repo.get("p1")
    assert loaded is not None
    assert loaded.checkpoints[0].status == CheckpointStatus.SKIPPED
    assert loaded.checkpoints[0].note == "方向已由导师指定"


async def test_sqlite_state_store_async_facade(repo):
    store = SqliteStateStore(repo)
    state = init_pipeline("p-async")
    await store.save(state)
    loaded = await store.get("p-async")
    assert loaded is not None
    assert loaded.project_id == "p-async"


def test_max_revision_rounds_persisted_roundtrip(repo):
    state = init_pipeline("p1", max_revision_rounds=3)
    repo.save(state)
    loaded = repo.get("p1")
    assert loaded is not None
    assert loaded.max_revision_rounds == 3


def test_migrates_legacy_table_without_max_revision_rounds(db):
    conn = db.get_connection()
    conn.execute(
        """CREATE TABLE research_pipelines (
            project_id TEXT PRIMARY KEY,
            current_stage TEXT NOT NULL,
            status TEXT NOT NULL,
            revision_round INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """INSERT INTO research_pipelines
           (project_id, current_stage, status, revision_round, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            "legacy",
            "ideation",
            "active",
            0,
            "2026-12-01T00:00:00+00:00",
            "2026-12-01T00:00:00+00:00",
        ),
    )
    conn.commit()

    repo = PipelineStateRepository(db)
    repo.ensure_schema()

    columns = [
        row[1] for row in conn.execute("PRAGMA table_info(research_pipelines)").fetchall()
    ]
    assert "max_revision_rounds" in columns
    loaded = repo.get("legacy")
    assert loaded is not None
    assert loaded.max_revision_rounds == 2


def test_auto_advance_fields_persisted_roundtrip(repo):
    from dataclasses import replace as _replace

    state = init_pipeline("p1", auto_advance=True)
    state = _replace(state, auto_advance_streak=3)
    repo.save(state)
    loaded = repo.get("p1")
    assert loaded is not None
    assert loaded.auto_advance is True
    assert loaded.auto_advance_streak == 3


def test_migrates_legacy_table_adds_auto_columns(db):
    conn = db.get_connection()
    conn.execute(
        """CREATE TABLE research_pipelines (
            project_id TEXT PRIMARY KEY,
            current_stage TEXT NOT NULL,
            status TEXT NOT NULL,
            revision_round INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """INSERT INTO research_pipelines
           (project_id, current_stage, status, revision_round, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            "legacy2",
            "ideation",
            "active",
            0,
            "2026-12-01T00:00:00+00:00",
            "2026-12-01T00:00:00+00:00",
        ),
    )
    conn.commit()
    repo = PipelineStateRepository(db)
    repo.ensure_schema()
    columns = [
        row[1] for row in conn.execute("PRAGMA table_info(research_pipelines)").fetchall()
    ]
    assert "auto_advance" in columns
    assert "auto_advance_streak" in columns
    loaded = repo.get("legacy2")
    assert loaded is not None
    assert loaded.auto_advance is False
    assert loaded.auto_advance_streak == 0
