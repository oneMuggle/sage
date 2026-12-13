"""Tests for M8: plan revision history + markdown export."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from backend.orchestration.plan_revisions import (
    list_plan_revisions,
    plan_to_markdown,
    record_plan_revision,
    write_plan_markdown,
)

# ---------------------------------------------------------------------------
# plan_to_markdown
# ---------------------------------------------------------------------------


class TestPlanToMarkdown:
    def test_basic_plan(self):
        plan_json = json.dumps({
            "tasks": [
                {"task_id": "t1", "agent_id": "primary", "goal": "Fix the bug",
                 "depends_on": []},
                {"task_id": "t2", "agent_id": "researcher", "goal": "Write tests",
                 "depends_on": ["t1"]},
            ],
            "reasoning": "Two-step fix",
        })
        md = plan_to_markdown("run_abc", plan_json)
        assert "# Plan — run_abc" in md
        assert "## Reasoning" in md
        assert "Two-step fix" in md
        assert "### t1  [primary]" in md
        assert "Fix the bug" in md
        assert "### t2  [researcher]" in md
        assert "depends_on: t1" in md

    def test_empty_tasks(self):
        plan_json = json.dumps({"tasks": [], "reasoning": ""})
        md = plan_to_markdown("run_xyz", plan_json)
        assert "_(no tasks)_" in md

    def test_invalid_json(self):
        md = plan_to_markdown("run_bad", "not valid json {{{")
        assert "raw plan not parseable" in md

    def test_no_reasoning_omits_section(self):
        plan_json = json.dumps({
            "tasks": [{"task_id": "t1", "agent_id": "primary",
                        "goal": "Do it", "depends_on": []}],
        })
        md = plan_to_markdown("run_nrs", plan_json)
        assert "## Reasoning" not in md
        assert "### t1" in md


# ---------------------------------------------------------------------------
# record_plan_revision / list_plan_revisions
# ---------------------------------------------------------------------------


class TestPlanRevisionPersistence:
    """Integration tests using real SQLite in tmp_path."""

    @pytest.fixture(autouse=True)
    def _setup_db(self, tmp_path, monkeypatch):
        """Patch database.get_database to use a temp SQLite DB with v28 schema."""
        import sqlite3

        db_path = tmp_path / "test.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orch_plan_revisions (
                revision_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                revision INTEGER NOT NULL,
                plan_json TEXT NOT NULL,
                reason TEXT,
                created_at INTEGER NOT NULL,
                UNIQUE(run_id, revision)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_orch_plan_revisions_run"
            " ON orch_plan_revisions(run_id, revision)"
        )
        conn.commit()

        fake_db = MagicMock()
        fake_db.get_connection.return_value = conn

        from backend.data import database as _db_mod

        monkeypatch.setattr(_db_mod, "get_database", lambda: fake_db)
        yield
        conn.close()

    def test_record_and_list(self):
        plan_v1 = json.dumps({"tasks": [{"task_id": "t1", "goal": "v1"}]})
        plan_v2 = json.dumps({"tasks": [{"task_id": "t1", "goal": "v2"}]})

        rev1 = record_plan_revision("run_1", plan_v1, reason="initial")
        rev2 = record_plan_revision("run_1", plan_v2, reason="updated scope")

        assert rev1 == 1
        assert rev2 == 2

        revisions = list_plan_revisions("run_1")
        assert len(revisions) == 2
        assert revisions[0]["revision"] == 1
        assert revisions[0]["reason"] == "initial"
        assert revisions[0]["plan"]["tasks"][0]["goal"] == "v1"
        assert revisions[1]["revision"] == 2
        assert revisions[1]["reason"] == "updated scope"

    def test_list_empty_run(self):
        assert list_plan_revisions("nonexistent_run") == []

    def test_sequential_per_run(self):
        """Revision numbers are per-run, not global."""
        record_plan_revision("run_a", "{}")
        record_plan_revision("run_b", "{}")
        rev_a2 = record_plan_revision("run_a", "{}")
        rev_b2 = record_plan_revision("run_b", "{}")
        assert rev_a2 == 2
        assert rev_b2 == 2

    def test_reason_none(self):
        record_plan_revision("run_nr", "{}")
        revisions = list_plan_revisions("run_nr")
        assert revisions[0]["reason"] is None


# ---------------------------------------------------------------------------
# write_plan_markdown
# ---------------------------------------------------------------------------


class TestWritePlanMarkdown:
    def test_writes_to_given_dir(self, tmp_path):
        plan_json = json.dumps({
            "tasks": [{"task_id": "t1", "agent_id": "primary", "goal": "做点事"}],
            "reasoning": "思路",
        })
        target = tmp_path / "plans"
        path = write_plan_markdown("run_w", plan_json, plans_dir=target)
        assert path is not None
        dest = target / "run_w-plan.md"
        assert dest.exists()
        assert "做点事" in dest.read_text(encoding="utf-8")

    def test_empty_plan_json_returns_none(self, tmp_path):
        assert write_plan_markdown("run_e", "", plans_dir=tmp_path) is None
        assert write_plan_markdown("run_e", None, plans_dir=tmp_path) is None

    def test_unwritable_dir_returns_none(self, tmp_path, monkeypatch):
        """写盘失败 → None（辅助功能不阻断确认流程）。"""
        monkeypatch.setattr(
            "backend.orchestration.plan_revisions.Path",
            lambda *_a, **_k: (_ for _ in ()).throw(OSError("read-only")),
        )
        assert write_plan_markdown("run_x", "{}", plans_dir=tmp_path) is None
