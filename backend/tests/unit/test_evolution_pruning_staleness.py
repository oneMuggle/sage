"""修剪的访问陈旧度 / 年龄归档 / semantic 容量测试（2026-12-10 P0）。

从 ``test_evolution_tasks.py`` 拆出，保持单文件 <800 行架构红线。
"""
from __future__ import annotations

from backend.scheduler.evolution import MemoryPruningTask
from backend.tests.unit.test_evolution_tasks import (
    MS_PER_DAY,
    _fetch_episodic,
<<<<<<< HEAD
=======
    _insert_agent,
>>>>>>> origin/main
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


def _insert_feedback(
    db, memory_id: str, memory_type: str = "episodic", feedback: str = "up"
) -> None:
    db.get_connection().execute(
        "INSERT OR REPLACE INTO memories_feedback"
        "(id, memory_id, memory_type, feedback, reason, created_at)"
        " VALUES (?,?,?,?,?,?)",
        [f"{memory_type}:{memory_id}", memory_id, memory_type, feedback, None, 1],
    )
    db.get_connection().commit()


class TestFeedbackProtection:
    """P1: 用户点赞（👍）的记忆在修剪中受保护。"""

    async def test_upvoted_low_value_memory_survives_hard_rule(self, setup_test_db):
        db = setup_test_db
        old = _now_ms() - 60 * MS_PER_DAY
        mid = _insert_episodic(
            db,
            content="用户点赞过的低价值记忆",
            importance=1,
            access_count=0,
            created_at=old,
        )
        _insert_feedback(db, mid)

        await MemoryPruningTask(db=db).run_async()

        row = _fetch_episodic(db, mid)
        assert row is not None
        assert row["is_valid"] == 1

    async def test_upvoted_old_memory_not_age_archived(self, setup_test_db):
        db = setup_test_db
        old = _now_ms() - 200 * MS_PER_DAY
        mid = _insert_episodic(
            db,
            content="用户点赞过的老记忆",
            importance=3,
            access_count=0,
            created_at=old,
        )
        _insert_feedback(db, mid)

        await MemoryPruningTask(db=db).run_async()

        assert _fetch_episodic(db, mid)["is_valid"] == 1

    async def test_recently_accessed_old_memory_is_not_archived(self, setup_test_db):
        """老但近 30 天仍被访问的低重要度记忆不归档。"""
        db = setup_test_db
        now_ms = _now_ms()
        db.get_connection().execute(
            "INSERT INTO memories_episodic"
            " (id, content, importance, access_count, accessed_at, created_at, is_valid, tags)"
            " VALUES (?,?,?,?,?,?,?,?)",
            [
                "m-recent-access",
                "老但仍在用的记忆",
                3,
                1,
                now_ms - MS_PER_DAY,
                now_ms - 200 * MS_PER_DAY,
                1,
                "[]",
            ],
        )
        db.get_connection().commit()

        await MemoryPruningTask(db=db).run_async()

        row = _fetch_episodic(db, "m-recent-access")
        assert row is not None
        assert row["is_valid"] == 1

    async def test_legacy_null_accessed_at_with_access_count_is_kept(
        self, setup_test_db
    ):
        """历史行 accessed_at 为 NULL 但 access_count>0：不能当陈旧硬删。"""
        db = setup_test_db
        old = _now_ms() - 60 * MS_PER_DAY
        db.get_connection().execute(
            "INSERT INTO memories_episodic"
            " (id, content, importance, access_count, accessed_at, created_at, is_valid, tags)"
            " VALUES (?,?,?,?,?,?,?,?)",
            ["m-legacy-null", "迁移前的旧记忆", 1, 2, None, old, 1, "[]"],
        )
        db.get_connection().commit()

        await MemoryPruningTask(db=db).run_async()

        row = _fetch_episodic(db, "m-legacy-null")
        assert row is not None
        assert row["is_valid"] == 1
<<<<<<< HEAD
=======

    async def test_retention_protected_duplicate_not_quality_pruned(
        self, setup_test_db
    ):
        """保留策略（None=永久）保护的近重复副本不得被质量合并清理。"""
        db = setup_test_db
        _insert_agent(db, "agent-forever", retention_days=None)
        content = "用户偏好深色主题界面配色方案"
        _insert_episodic(
            db, content=content, importance=5, access_count=3, created_at=_now_ms()
        )
        protected_copy = _insert_episodic(
            db,
            content=content,
            importance=1,
            access_count=0,
            created_at=_now_ms() - 200 * MS_PER_DAY,
            agent_id="agent-forever",
        )

        await MemoryPruningTask(db=db).run_async()

        assert _fetch_episodic(db, protected_copy)["is_valid"] == 1
>>>>>>> origin/main
