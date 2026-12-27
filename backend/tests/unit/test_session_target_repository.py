"""TEC M1 会话目标仓储（``session_target``）单元测试。

用真实 SQLite（conftest 自动建临时库 + 跑 init_db，v25 迁移就位）验 SQL 层语义：
upsert 幂等、会话级单飞认领 CAS、lease 心跳、相位/计数写入、UTC 时间戳解析。

与 ``test_goal_continuation_driver.py`` 分工：那边用内存假仓库验驱动逻辑；
这里用真实 SQLite 验 CAS 这些在内存 mock 上验不出来的性质。
"""
# ruff: noqa: DTZ001, DTZ003 — 测试直接读 DB 原始 ISO 字符串作比对，不走 tz 解析。

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from backend.data.database import get_database
from backend.data.session_target_repository import SessionTargetRepository
from backend.domain.session_target import (
    PHASE_ACTIVE,
    PHASE_BLOCKED,
    PHASE_COMPLETE,
    PHASE_PAUSED,
)


def _raw_lease_expires(session_id: str) -> Optional[str]:
    conn = get_database().get_connection()
    row = conn.execute(
        "SELECT lease_expires_at FROM session_target WHERE session_id = ?",
        (session_id,),
    ).fetchone()
    return row["lease_expires_at"] if row else None


class TestUpsertAndQueries:
    def test_upsert_creates_active_target(self):
        repo = SessionTargetRepository()
        target = repo.upsert("sess-1", "goal-1")
        assert target.session_id == "sess-1"
        assert target.goal_id == "goal-1"
        assert target.phase == PHASE_ACTIVE
        assert target.consecutive_blocked == 0
        assert target.is_active is True
        assert target.last_continued_at is None
        assert target.created_at is not None
        assert target.updated_at is not None

    def test_upsert_is_idempotent_and_resets_blocked_count(self):
        repo = SessionTargetRepository()
        first = repo.upsert("sess-1", "goal-1")
        repo.set_blocked_count("sess-1", 3)
        second = repo.upsert("sess-1", "goal-1")
        assert second.goal_id == "goal-1"
        assert second.consecutive_blocked == 0
        assert second.created_at == first.created_at
        assert second.updated_at >= first.updated_at

    def test_upsert_switches_goal_id(self):
        repo = SessionTargetRepository()
        repo.upsert("sess-1", "goal-old")
        repo.upsert("sess-1", "goal-new")
        target = repo.get("sess-1")
        assert target is not None
        assert target.goal_id == "goal-new"

    def test_get_returns_none_for_unknown_session(self):
        assert SessionTargetRepository().get("nope") is None

    def test_get_by_goal_returns_latest_updated(self):
        repo = SessionTargetRepository()
        repo.upsert("sess-a", "goal-shared")
        repo.upsert("sess-b", "goal-shared")
        target = repo.get_by_goal("goal-shared")
        assert target is not None
        assert target.session_id == "sess-b"

    def test_get_by_goal_returns_none_when_missing(self):
        assert SessionTargetRepository().get_by_goal("nope") is None

    def test_list_active_filters_phase(self):
        repo = SessionTargetRepository()
        repo.upsert("sess-a", "goal-a")
        repo.upsert("sess-b", "goal-b")
        repo.set_phase("sess-b", PHASE_COMPLETE)
        active = repo.list_active()
        ids = [t.session_id for t in active]
        assert "sess-a" in ids
        assert "sess-b" not in ids

    def test_delete_returns_true_and_removes(self):
        repo = SessionTargetRepository()
        repo.upsert("sess-1", "goal-1")
        assert repo.delete("sess-1") is True
        assert repo.get("sess-1") is None
        assert repo.delete("sess-1") is False


class TestPhaseAndCountWrites:
    def test_set_phase_updates_timestamp(self):
        repo = SessionTargetRepository()
        repo.upsert("sess-1", "goal-1")
        before = repo.get("sess-1").updated_at
        assert repo.set_phase("sess-1", PHASE_PAUSED) is True
        target = repo.get("sess-1")
        assert target.phase == PHASE_PAUSED
        assert target.is_active is False
        assert target.updated_at >= before

    def test_set_phase_returns_false_when_missing(self):
        assert SessionTargetRepository().set_phase("nope", PHASE_BLOCKED) is False

    def test_set_blocked_count_clamps_to_zero(self):
        repo = SessionTargetRepository()
        repo.upsert("sess-1", "goal-1")
        repo.set_blocked_count("sess-1", -5)
        assert repo.get("sess-1").consecutive_blocked == 0

    def test_touch_continued_records_time(self):
        repo = SessionTargetRepository()
        repo.upsert("sess-1", "goal-1")
        assert repo.touch_continued("sess-1") is True
        target = repo.get("sess-1")
        assert target.last_continued_at is not None
        assert target.last_continued_at.tzinfo is not None


class TestSingleFlightClaim:
    def test_try_claim_exclusive(self):
        repo = SessionTargetRepository()
        repo.upsert("sess-1", "goal-1")
        assert repo.try_claim("sess-1") is True
        assert repo.try_claim("sess-1") is False

    def test_try_claim_on_missing_session_is_false(self):
        assert SessionTargetRepository().try_claim("nope") is False

    def test_release_claim_allows_reclaim(self):
        repo = SessionTargetRepository()
        repo.upsert("sess-1", "goal-1")
        repo.try_claim("sess-1")
        repo.release_claim("sess-1")
        assert repo.try_claim("sess-1") is True

    def test_heartbeat_extends_lease_expires(self):
        repo = SessionTargetRepository()
        repo.upsert("sess-1", "goal-1")
        repo.try_claim("sess-1", lease_seconds=1)
        before = _raw_lease_expires("sess-1")
        repo.heartbeat_lease("sess-1", lease_seconds=3600)
        after = _raw_lease_expires("sess-1")
        assert before is not None
        assert after is not None
        assert datetime.fromisoformat(after) > datetime.fromisoformat(before)

    def test_heartbeat_noop_without_claim(self):
        repo = SessionTargetRepository()
        repo.upsert("sess-1", "goal-1")
        repo.heartbeat_lease("sess-1", lease_seconds=3600)
        assert _raw_lease_expires("sess-1") is None


class TestTimestampParsing:
    def test_timestamps_are_utc_aware(self):
        repo = SessionTargetRepository()
        repo.upsert("sess-1", "goal-1")
        target = repo.get("sess-1")
        for ts in (target.created_at, target.updated_at):
            assert ts is not None
            assert ts.tzinfo is not None
            assert ts.utcoffset() == timedelta(0)

    def test_to_dict_serializes_timestamps_as_iso(self):
        repo = SessionTargetRepository()
        repo.upsert("sess-1", "goal-1")
        repo.touch_continued("sess-1")
        payload = repo.get("sess-1").to_dict()
        assert payload["session_id"] == "sess-1"
        assert payload["goal_id"] == "goal-1"
        assert payload["phase"] == PHASE_ACTIVE
        assert payload["last_continued_at"] is not None
        # 可被 datetime.fromisoformat 解析
        datetime.fromisoformat(payload["last_continued_at"])
