"""v54 迁移：hive_rooms / hive_room_events 表存在与幂等。"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.unit


def test_hive_tables_created():
    from backend.data.database import get_database

    conn = get_database().get_connection()
    names = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('hive_rooms', 'hive_room_events', 'hive_seat_cursors')"
        ).fetchall()
    }
    assert names == {"hive_rooms", "hive_room_events", "hive_seat_cursors"}

    room_cols = {row[1] for row in conn.execute("PRAGMA table_info(hive_rooms)")}
    assert {
        "room_id",
        "title",
        "cwd",
        "each",
        "status",
        "created_at",
        "updated_at",
        "last_clock",
        "last_event_id",
        "paused",
        "finished_at",
    } <= room_cols

    ev_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(hive_room_events)")
    }
    assert {
        "room_id",
        "event_id",
        "clock",
        "time",
        "by",
        "on_rev",
        "kind",
        "payload",
    } <= ev_cols


def test_migration_registered_and_idempotent():
    from backend.data.database import get_database
    from backend.data.migrations.runner import MIGRATIONS, run_pending_migrations

    versions = [v for v, _, _ in MIGRATIONS]
    assert versions == sorted(versions)
    assert versions[-1] == 56
    assert "hive_rooms" in {name for _, name, _ in MIGRATIONS}
    assert "hive_seat_cursors" in {name for _, name, _ in MIGRATIONS}

    conn = get_database().get_connection()
    # conftest 已跑过 init_db → 再造一次应无待应用迁移（幂等）。
    assert run_pending_migrations(conn) == []
    # 直接重放一次迁移函数也不报错（IF NOT EXISTS 幂等）。
    from backend.data.migrations.v54_hive_rooms import _v54_hive_rooms

    _v54_hive_rooms(conn)
