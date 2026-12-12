"""P2: /memory/archived 只读归档列表（软失效行）。"""
from __future__ import annotations

import pytest

from backend.api import legacy_memory_archive_routes as routes
from backend.tests.conftest import ensure_session


class _FakeStore:
    def __init__(self, db) -> None:
        self.db = db


class _FakeMM:
    def __init__(self, db) -> None:
        self.episodic = _FakeStore(db)


def test_lists_archived_rows_newest_first(monkeypatch, setup_test_db) -> None:
    db = setup_test_db
    ensure_session(db, "s1")
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO memories_episodic (id, session_id, content, importance, created_at, is_valid, invalid_at)"
        " VALUES (?,?,?,?,?,?,?)",
        ["e-arch", "s1", "已归档的情景记忆", 3, 1000, 0, 5000],
    )
    conn.execute(
        "INSERT INTO memories_episodic (id, session_id, content, importance, created_at, is_valid)"
        " VALUES (?,?,?,?,?,?)",
        ["e-live", "s1", "仍在用的情景记忆", 5, 1000, 1],
    )
    conn.execute(
        "INSERT INTO memories_semantic (id, content, created_at, invalid_at)"
        " VALUES (?,?,?,?)",
        ["s-arch", "已归档的语义记忆", 1000, 6000],
    )
    conn.commit()
    monkeypatch.setattr(routes, "get_memory_manager", lambda: _FakeMM(db))

    result = routes.list_archived_memories(page=1, page_size=20)

    assert result["total"] == 2
    assert [it["id"] for it in result["items"]] == ["s-arch", "e-arch"]
    assert result["items"][0]["memory_type"] == "semantic"
    assert result["items"][0]["archived_at_ms"] == 6000
    assert result["items"][1]["memory_type"] == "episodic"
    assert result["items"][1]["importance"] == 3
