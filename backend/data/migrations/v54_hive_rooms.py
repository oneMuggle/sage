# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v54：蜂巢群（Hive room）事件记录表与房间表（Agent Hive P1，2026-12-26）。

- ``hive_rooms``：群的一行物化状态（标题/工作目录/each/paused/status/
  last_clock/last_event_id）——事件表是唯一真源，本表只为列表与快速查询；
- ``hive_room_events``：群的事件记录（append-only）——``event_id`` 为 room
  内逻辑时钟 ``e1, e2, ...``，``payload`` 为 JSON；``on_rev`` 记录 CAS
  基线（改动基于哪一次改动之上）。

幂等：全部 ``CREATE ... IF NOT EXISTS``。
"""

from __future__ import annotations

from typing import Any


def _v54_hive_rooms(conn: Any) -> None:
    """Create ``hive_rooms`` / ``hive_room_events`` tables."""
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS hive_rooms (
            room_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            cwd TEXT,
            each INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            last_clock INTEGER NOT NULL DEFAULT 0,
            last_event_id TEXT,
            paused INTEGER NOT NULL DEFAULT 0,
            finished_at INTEGER
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS hive_room_events (
            room_id TEXT NOT NULL,
            event_id TEXT NOT NULL,
            clock INTEGER NOT NULL,
            time INTEGER NOT NULL,
            by TEXT NOT NULL,
            on_rev TEXT,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            PRIMARY KEY (room_id, event_id)
        )
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_hive_room_events_room "
        "ON hive_room_events(room_id, event_id)"
    )
    conn.commit()


__all__ = ["_v54_hive_rooms"]
