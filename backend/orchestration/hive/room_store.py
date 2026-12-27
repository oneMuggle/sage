# ruff: noqa: UP006, UP007, UP035, UP045 — Python 3.8 兼容（win7 LTS）
"""群存储（Agent Hive P1）：``hive_rooms`` / ``hive_room_events`` 的 SQLite 读写。

事件表是唯一真源（append-only）；``hive_rooms`` 行是物化状态（列表/快查用：
随 ``append_event`` 同步 ``last_clock`` / ``last_event_id`` / ``updated_at`` /
``paused``；``status`` / ``finished_at`` 由 service 经 ``update_room_flags``
同步）。写路径全部经 ``_SQLITE_LOCK``。
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Dict, List, Optional

from backend.data.database import _SQLITE_LOCK, get_database


def _clock_from_event_id(event_id: Any) -> int:
    """把 ``e<N>`` 解析回逻辑时钟序号；非法返回 0（after 过滤起点）。"""
    text = str(event_id or "")
    if text.startswith("e") and text[1:].isdigit():
        return int(text[1:])
    return 0


class HiveRoomStore:
    """hive_rooms / hive_room_events 读写。"""

    def __init__(self) -> None:
        self.db = get_database()

    # ------------------------------------------------------------------ rooms

    def create_room(
        self, *, title: str, cwd: Optional[str] = None, each: bool = False
    ) -> Dict[str, Any]:
        """建房间行（空事件流；事件由 service 立即 append）。"""
        room_id = f"room-{uuid.uuid4().hex[:12]}"
        now = int(time.time() * 1000)
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            conn.execute(
                """
                INSERT INTO hive_rooms (
                    room_id, title, cwd, each, status, created_at, updated_at,
                    last_clock, last_event_id, paused
                ) VALUES (?, ?, ?, ?, 'open', ?, ?, 0, NULL, 0)
                """,
                (room_id, title, cwd, 1 if each else 0, now, now),
            )
            conn.commit()
        return self.get_room(room_id) or {}

    def get_room(self, room_id: str) -> Optional[Dict[str, Any]]:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM hive_rooms WHERE room_id = ?", (room_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def list_rooms(self, limit: int = 100) -> List[Dict[str, Any]]:
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT * FROM hive_rooms ORDER BY updated_at DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]

    def update_room_flags(
        self,
        room_id: str,
        *,
        paused: Optional[bool] = None,
        status: Optional[str] = None,
        finished_at: Optional[int] = None,
        clear_finished: bool = False,
    ) -> None:
        """同步物化状态列（None = 不改；clear_finished 清 finished_at）。"""
        sets: List[str] = []
        params: List[Any] = []
        if paused is not None:
            sets.append("paused = ?")
            params.append(1 if paused else 0)
        if status is not None:
            sets.append("status = ?")
            params.append(str(status))
        if finished_at is not None:
            sets.append("finished_at = ?")
            params.append(int(finished_at))
        if clear_finished:
            sets.append("finished_at = NULL")
        if not sets:
            return
        params.append(room_id)
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            conn.execute(
                "UPDATE hive_rooms SET " + ", ".join(sets) + " WHERE room_id = ?",
                tuple(params),
            )
            conn.commit()

    # -------------------------------------------------------------- 唤醒游标

    def get_wake_cursors(self, room_id: str) -> Dict[str, str]:
        """座位 → told_event_id（未记录的座位缺省，等价"从未送达"）。"""
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT seat_id, told_event_id FROM hive_seat_cursors "
            "WHERE room_id = ?",
            (room_id,),
        ).fetchall()
        return {
            str(r["seat_id"]): str(r["told_event_id"])
            for r in rows
            if r["told_event_id"]
        }

    def set_wake_cursor(
        self, room_id: str, seat_id: str, event_id: Optional[str]
    ) -> None:
        """写座位唤醒游标（upsert）。"""
        now = int(time.time() * 1000)
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            conn.execute(
                """
                INSERT INTO hive_seat_cursors (
                    room_id, seat_id, told_event_id, updated_at
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(room_id, seat_id) DO UPDATE SET
                    told_event_id = excluded.told_event_id,
                    updated_at = excluded.updated_at
                """,
                (room_id, seat_id, event_id, now),
            )
            conn.commit()

    # ----------------------------------------------------------------- events

    def append_event(
        self,
        room_id: str,
        kind: str,
        by: str,
        payload: Dict[str, Any],
        on_rev: Optional[str] = None,
        now_ms: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """追加一条事件（逻辑时钟 ``e{last_clock+1}``）；房间不存在返回 None。"""
        now = int(time.time() * 1000) if now_ms is None else int(now_ms)
        body = dict(payload or {})
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            row = conn.execute(
                "SELECT last_clock FROM hive_rooms WHERE room_id = ?", (room_id,)
            ).fetchone()
            if row is None:
                return None
            clock = int(row["last_clock"] or 0) + 1
            event_id = f"e{clock}"
            conn.execute(
                """
                INSERT INTO hive_room_events (
                    room_id, event_id, clock, time, by, on_rev, kind, payload
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    room_id,
                    event_id,
                    clock,
                    now,
                    by,
                    on_rev,
                    kind,
                    json.dumps(body, ensure_ascii=False),
                ),
            )
            if kind == "paused":
                conn.execute(
                    "UPDATE hive_rooms SET updated_at = ?, last_clock = ?, "
                    "last_event_id = ?, paused = ? WHERE room_id = ?",
                    (now, clock, event_id, 1 if body.get("paused") else 0, room_id),
                )
            else:
                conn.execute(
                    "UPDATE hive_rooms SET updated_at = ?, last_clock = ?, "
                    "last_event_id = ? WHERE room_id = ?",
                    (now, clock, event_id, room_id),
                )
            conn.commit()
        return {
            "room_id": room_id,
            "event_id": event_id,
            "clock": clock,
            "time": now,
            "by": by,
            "on_rev": on_rev,
            "kind": kind,
            "payload": body,
        }

    def list_events(
        self, room_id: str, after_event_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """按逻辑时钟升序列出事件；``after_event_id`` 之后开始（增量读）。"""
        conn = self.db.get_connection()
        sql = "SELECT * FROM hive_room_events WHERE room_id = ?"
        params: List[Any] = [room_id]
        if after_event_id is not None:
            sql += " AND clock > ?"
            params.append(_clock_from_event_id(after_event_id))
        sql += " ORDER BY clock ASC"
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [self._row_to_event(r) for r in rows]

    @staticmethod
    def _row_to_event(row: Any) -> Dict[str, Any]:
        try:
            payload = json.loads(row["payload"]) if row["payload"] else {}
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        return {
            "room_id": row["room_id"],
            "event_id": row["event_id"],
            "clock": row["clock"],
            "time": row["time"],
            "by": row["by"],
            "on_rev": row["on_rev"],
            "kind": row["kind"],
            "payload": payload,
        }


__all__ = ["HiveRoomStore"]
