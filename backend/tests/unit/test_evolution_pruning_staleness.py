"""修剪的访问陈旧度 / 年龄归档 / semantic 容量测试（2026-12-10 P0）。

从 ``test_evolution_tasks.py`` 拆出，保持单文件 <800 行架构红线。
"""
from __future__ import annotations

from backend.scheduler.evolution import MemoryPruningTask
from backend.tests.unit.test_evolution_tasks import (
    MS_PER_DAY,
    _fetch_episodic,
    _insert_episodic,
    _now_ms,
)


class TestPruningStaleness:
    """2026-12-10 P0：访问陈旧替代 access_count=0；年龄归档；semantic 容量。"""

    async def test_accessed_long_ago_low_value_row_is_pruned(self, setup_test_db):
        db = setup_test_db
        now_ms = _now_ms()
        old = now_ms - 60 * MS_PER_DAY
        db.get_connection().execute(
            "INSERT INTO memories_episodic"
            " (id, content, importance, access_count, accessed_at, created_at, is_valid, tags)"
            " VALUES (?,?,?,?,?,?,?,?)",
            ["m-stale", "旧的低价值记忆", 1, 5, old, old, 1, "[]"],
        )
        db.get_connection().commit()

        await MemoryPruningTask(db=db).run_async()

        row = db.get_connection().execute(
            "SELECT is_valid FROM memories_episodic WHERE id='m-stale'"
        ).fetchone()
        assert row is None  # 规则 3 为硬删

    async def test_age_archive_soft_invalidates(self, setup_test_db):
        db = setup_test_db
        old = _now_ms() - 200 * MS_PER_DAY
        mid = _insert_episodic(
            db, content="半年前的普通记忆", importance=3, access_count=2, created_at=old
        )
        db.get_connection().commit()

        await MemoryPruningTask(db=db).run_async()

        row = _fetch_episodic(db, mid)
        assert row is not None
        assert row["is_valid"] == 0
        assert row["invalid_at"] is not None

    async def test_semantic_capacity_invalidates_oldest(self, setup_test_db):
        db = setup_test_db
        now_ms = _now_ms()
        for i, age_days in enumerate((300, 200, 100)):
            db.get_connection().execute(
                "INSERT INTO memories_semantic (id, content, created_at)"
                " VALUES (?,?,?)",
                ["sem-%d" % i, "语义记忆%d" % i, now_ms - age_days * MS_PER_DAY],
            )
        db.get_connection().commit()

        await MemoryPruningTask(
            db=db, config={"max_semantic_memories": 2}
        ).run_async()

        rows = db.get_connection().execute(
            "SELECT id FROM memories_semantic WHERE invalid_at IS NULL ORDER BY id"
        ).fetchall()
        assert [r["id"] for r in rows] == ["sem-1", "sem-2"]
