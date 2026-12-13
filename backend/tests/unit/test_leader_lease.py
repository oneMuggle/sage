"""多实例调度 leader lease（Phase 3）单元测试。"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import pytest

from backend.data.migrations.v35_service_leases import _v35_service_leases
from backend.services.leader_lease import LeaderLease


class _FakeDB:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def get_connection(self) -> sqlite3.Connection:
        return self._conn


class _Clock:
    """可控 UTC 时钟。"""

    def __init__(self) -> None:
        self.now = datetime(
            2026, 12, 6, 10, 0, 0, tzinfo=timezone.utc  # noqa: UP017 — datetime.UTC 是 Py 3.11+
        )

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


@pytest.fixture()
def conn() -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    _v35_service_leases(connection)
    yield connection
    connection.close()


def _lease(
    conn: sqlite3.Connection,
    instance_id: str = "inst-a",
    clock: Optional[Callable[[], Any]] = None,
    ttl_seconds: float = 90.0,
    heartbeat_seconds: float = 30.0,
) -> LeaderLease:
    return LeaderLease(
        instance_id=instance_id,
        clock=clock,
        ttl_seconds=ttl_seconds,
        heartbeat_seconds=heartbeat_seconds,
        db=_FakeDB(conn),
    )


def test_v35_migration_creates_table_idempotently(conn: sqlite3.Connection) -> None:
    _v35_service_leases(conn)

    columns = {row["name"] for row in conn.execute("PRAGMA table_info(service_leases)")}
    assert columns == {"lease_name", "holder_id", "heartbeat_at", "expires_at"}


class TestAcquire:
    def test_first_instance_acquires(self, conn: sqlite3.Connection) -> None:
        assert _lease(conn, "inst-a").try_acquire() is True

    def test_second_instance_blocked_while_lease_valid(
        self, conn: sqlite3.Connection
    ) -> None:
        clock = _Clock()
        assert _lease(conn, "inst-a", clock).try_acquire() is True
        clock.advance(10)
        assert _lease(conn, "inst-b", clock).try_acquire() is False

    def test_same_instance_reacquire_refreshes(self, conn: sqlite3.Connection) -> None:
        clock = _Clock()
        lease = _lease(conn, "inst-a", clock)
        assert lease.try_acquire() is True
        clock.advance(30)
        assert lease.try_acquire() is True
        holder = lease.current_holder() or {}
        assert holder.get("is_holder") is True

    def test_expired_lease_taken_over(self, conn: sqlite3.Connection) -> None:
        clock = _Clock()
        first = _lease(conn, "inst-a", clock, ttl_seconds=90)
        assert first.try_acquire() is True
        clock.advance(91)
        assert first.is_holder() is False
        second = _lease(conn, "inst-b", clock)
        assert second.try_acquire() is True
        assert second.is_holder() is True


class TestRenewAndRelease:
    def test_holder_renews_and_extends(self, conn: sqlite3.Connection) -> None:
        clock = _Clock()
        lease = _lease(conn, "inst-a", clock, ttl_seconds=90)
        assert lease.try_acquire() is True
        clock.advance(60)
        assert lease.renew() is True
        clock.advance(60)  # 120s since acquire，但续约后仍在 90s 内
        assert lease.is_holder() is True

    def test_non_holder_renew_fails(self, conn: sqlite3.Connection) -> None:
        clock = _Clock()
        assert _lease(conn, "inst-a", clock).try_acquire() is True
        clock.advance(10)
        assert _lease(conn, "inst-b", clock).renew() is False

    def test_expired_holder_renew_fails(self, conn: sqlite3.Connection) -> None:
        clock = _Clock()
        lease = _lease(conn, "inst-a", clock, ttl_seconds=90)
        assert lease.try_acquire() is True
        clock.advance(91)
        assert lease.renew() is False

    def test_release_frees_lease_for_others(self, conn: sqlite3.Connection) -> None:
        clock = _Clock()
        first = _lease(conn, "inst-a", clock)
        assert first.try_acquire() is True
        first.release()
        assert first.current_holder() is None
        assert _lease(conn, "inst-b", clock).try_acquire() is True


class TestCurrentHolder:
    def test_current_holder_reports_fields(self, conn: sqlite3.Connection) -> None:
        clock = _Clock()
        lease = _lease(conn, "inst-a", clock)
        lease.try_acquire()

        holder = lease.current_holder()
        assert holder is not None
        assert holder["holder_id"] == "inst-a"
        assert holder["is_holder"] is True
        assert holder["is_expired"] is False
        assert holder["expires_at"] > holder["heartbeat_at"]

    def test_current_holder_none_without_row(self, conn: sqlite3.Connection) -> None:
        assert _lease(conn, "inst-a").current_holder() is None


class TestHeartbeat:
    @pytest.mark.asyncio()
    async def test_heartbeat_keeps_lease(self, conn: sqlite3.Connection) -> None:
        lease = _lease(conn, "inst-a", heartbeat_seconds=0.01)
        assert lease.try_acquire() is True
        lost = []
        await lease.start_heartbeat(on_lost=lambda: lost.append(True))
        await asyncio.sleep(0.05)
        assert lease.is_holder() is True
        assert lost == []
        await lease.stop()
        assert lease.current_holder() is None

    @pytest.mark.asyncio()
    async def test_heartbeat_triggers_on_lost_when_stolen(
        self, conn: sqlite3.Connection
    ) -> None:
        lease = _lease(conn, "inst-a", heartbeat_seconds=0.01)
        assert lease.try_acquire() is True
        conn.execute(
            "UPDATE service_leases SET holder_id = 'intruder' "
            "WHERE lease_name = 'scheduler'"
        )
        conn.commit()

        lost = []
        await lease.start_heartbeat(on_lost=lambda: lost.append(True))
        for _ in range(100):
            if lost:
                break
            await asyncio.sleep(0.01)
        try:
            assert lost == [True]
        finally:
            await lease.stop()
