"""Wave 2 P1-4 — OrchTaskRepository 单测。

Plan Step 1:OrchTaskRepository CRUD roundtrip(失败 → 通过)。
"""
from __future__ import annotations

import pytest

from backend.data import database as db_mod
from backend.data.orch_task_repo import OrchTaskRepository


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    """tmp DB + SAGE_DB_PATH env + 重置全局 _db 单例。"""
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("SAGE_DB_PATH", str(db_path))
    monkeypatch.setattr(db_mod, "_db", None)
    db = db_mod.get_database()
    db.init_db()
    return OrchTaskRepository()


def _upsert_run(run_id: str = "orch-1") -> None:
    """helper:写入一个 orch_run 外键供 task 引用。"""
    from backend.data.orch_run_repo import OrchRun, OrchRunRepository

    OrchRunRepository().upsert(OrchRun(
        run_id=run_id, session_id="s", status="running",
        created_at=1000, plan_json="{}",
    ))


def test_orch_tasks_schema_has_parent_and_depth_columns(tmp_path, monkeypatch):
    """orch_tasks 表必须包含 parent_task_id 和 depth 列。"""
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("SAGE_DB_PATH", str(db_path))
    monkeypatch.setattr(db_mod, "_db", None)
    db = db_mod.get_database()
    db.init_db()

    conn = db.get_connection()
    cursor = conn.execute("PRAGMA table_info(orch_tasks)")
    columns = {row["name"]: row["type"] for row in cursor.fetchall()}

    assert "parent_task_id" in columns
    assert columns["parent_task_id"] == "TEXT"
    assert "depth" in columns
    assert columns["depth"] == "INTEGER"


def test_mark_failed_updates_non_done_only(repo):
    """C3（2026-12-05）：孤儿对账只把未完成任务置 failed，不覆盖 done。"""
    _upsert_run("orch-mf")
    for tid, status in (("t1", "running"), ("t2", "done")):
        repo.upsert_state(
            task_id=tid, run_id="orch-mf", agent_id="a", goal="g", status=status
        )

    assert repo.mark_failed("orch-mf", "t1", "orphaned_after_restart") is True
    got = repo.get("orch-mf", "t1")
    assert got is not None
    assert got.status == "failed"
    assert got.error == "orphaned_after_restart"

    assert repo.mark_failed("orch-mf", "t2", "x") is False
    assert repo.get("orch-mf", "t2").status == "done"


def test_upsert_state_roundtrips_hierarchy_fields(repo):
    _upsert_run()
    _upsert_run()
    repo.upsert_state(
        task_id="child",
        run_id="orch-1",
        agent_id="writer",
        goal="child",
        status="done",
        parent_task_id="root",
        depth=1,
    )

    row = repo.get("orch-1", "child")
    assert row is not None
    assert row.parent_task_id == "root"
    assert row.depth == 1


def test_upsert_state_defaults_hierarchy_fields(repo):
    _upsert_run()
    repo.upsert_state(
        task_id="root",
        run_id="orch-1",
        agent_id="writer",
        goal="root",
        status="queued",
    )

    row = repo.get("orch-1", "root")
    assert row is not None
    assert row.parent_task_id is None
    assert row.depth == 0



def test_upsert_state_insert_and_get(repo):
    """upsert_state 插入新行 → get 拿到全部字段。"""
    _upsert_run()
    repo.upsert_state(
        task_id="t1",
        run_id="orch-1",
        agent_id="primary",
        goal="write tests",
        status="running",
        blocked_by=["t0"],
        scratch_dir="/tmp/x",
        started_at=100,
    )
    row = repo.get("orch-1", "t1")
    assert row is not None
    assert row.task_id == "t1"
    assert row.run_id == "orch-1"
    assert row.agent_id == "primary"
    assert row.goal == "write tests"
    assert row.status == "running"
    assert row.retry_count == 0
    assert row.blocked_by == ["t0"]
    assert row.scratch_dir == "/tmp/x"
    assert row.started_at == 100
    assert row.finished_at is None


def test_upsert_state_updates_on_conflict(repo):
    """同一 task_id 二次 upsert_state → status / retry_count / finished_at 更新。"""
    _upsert_run()
    repo.upsert_state(
        task_id="t1", run_id="orch-1", agent_id="primary",
        goal="g", status="running",
    )
    repo.upsert_state(
        task_id="t1", run_id="orch-1", agent_id="primary",
        goal="g", status="done", retry_count=2, finished_at=999,
    )
    row = repo.get("orch-1", "t1")
    assert row.status == "done"
    assert row.retry_count == 2
    assert row.finished_at == 999


def test_list_by_run_orders_by_task_id_asc(repo):
    """list_by_run 按 task_id ASC 返回所有该 run 的 task。"""
    _upsert_run()
    _upsert_run("orch-other")
    repo.upsert_state(task_id="t2", run_id="orch-1", agent_id="primary", goal="g2", status="queued")
    repo.upsert_state(task_id="t1", run_id="orch-1", agent_id="primary", goal="g1", status="queued")
    repo.upsert_state(task_id="t3", run_id="orch-other", agent_id="primary", goal="g3", status="queued")
    rows = repo.list_by_run("orch-1")
    assert [r.task_id for r in rows] == ["t1", "t2"]
    assert all(r.run_id == "orch-1" for r in rows)


def test_get_missing_returns_none(repo):
    """不存在的 (run_id, task_id) → None。"""
    assert repo.get("orch-1", "nope") is None


def test_blocked_by_roundtrip_json(repo):
    """blocked_by list → JSON 字符串存,读回时还原为 list。"""
    _upsert_run()
    repo.upsert_state(
        task_id="t1", run_id="orch-1", agent_id="primary",
        goal="g", status="queued", blocked_by=["a", "b", "c"],
    )
    row = repo.get("orch-1", "t1")
    assert row.blocked_by == ["a", "b", "c"]


def test_orch_tasks_schema_has_no_cost_usd_column(tmp_path, monkeypatch):
    """M4.3b: orch_tasks 刻意**不存**金额 —— 金额以 usage_events 为唯一
    真相源（按 run_id 聚合）；任务行即使已按 run 隔离（复合主键），金额
    仍留在账本层，避免计费口径在两张表间漂移。"""
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("SAGE_DB_PATH", str(db_path))
    monkeypatch.setattr(db_mod, "_db", None)
    db = db_mod.get_database()
    db.init_db()

    columns = {
        row["name"]: row["type"]
        for row in db.get_connection().execute("PRAGMA table_info(orch_tasks)")
    }
    assert "cost_usd" not in columns


def test_schema_primary_key_is_composite(tmp_path, monkeypatch):
    """2026-11-24: orch_tasks 主键必须是 (run_id, task_id) 复合主键。"""
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("SAGE_DB_PATH", str(db_path))
    monkeypatch.setattr(db_mod, "_db", None)
    db = db_mod.get_database()
    db.init_db()

    rows = db.get_connection().execute("PRAGMA table_info(orch_tasks)").fetchall()
    pk_columns = {row["name"] for row in rows if row["pk"] > 0}
    assert pk_columns == {"run_id", "task_id"}


def test_same_task_id_in_two_runs_stored_independently(repo):
    """计划编号 t1..tN 跨 run 复用 —— 第二个 run 的 upsert 不得覆盖第一个
    run 的行，两个 run 的历史任务行都保留。"""
    _upsert_run("orch-1")
    _upsert_run("orch-other")
    repo.upsert_state(
        task_id="t1", run_id="orch-1", agent_id="primary",
        goal="first run", status="done", finished_at=999,
    )
    repo.upsert_state(
        task_id="t1", run_id="orch-other", agent_id="primary",
        goal="second run", status="running",
    )

    first = repo.get("orch-1", "t1")
    second = repo.get("orch-other", "t1")
    assert first is not None
    assert second is not None
    assert first.goal == "first run"
    assert first.status == "done"
    assert first.finished_at == 999
    assert second.goal == "second run"
    assert second.status == "running"
    assert [row.task_id for row in repo.list_by_run("orch-1")] == ["t1"]
    assert [row.task_id for row in repo.list_by_run("orch-other")] == ["t1"]

    # steer 审计计数同样按 run 隔离
    assert repo.bump_revision_for_steer("orch-1", "t1") is True
    assert repo.get("orch-1", "t1").revision == 1
    assert repo.get("orch-other", "t1").revision == 0
