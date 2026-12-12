"""P2: /memory/archived 只读归档列表（软失效行）。"""
from __future__ import annotations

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


def test_user_deleted_rows_are_not_listed(monkeypatch, setup_test_db) -> None:
    """用户删除（is_valid=0 且 invalid_at 为 NULL）不是归档，不得出现。"""
    db = setup_test_db
    ensure_session(db, "s1")
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO memories_episodic (id, session_id, content, importance, created_at, is_valid)"
        " VALUES (?,?,?,?,?,?)",
        ["e-user-deleted", "s1", "用户主动删除", 5, 1000, 0],
    )
    conn.commit()
    monkeypatch.setattr(routes, "get_memory_manager", lambda: _FakeMM(db))

    result = routes.list_archived_memories(page=1, page_size=20)

    assert result["total"] == 0
    assert result["items"] == []


def test_pagination_is_clamped(monkeypatch, setup_test_db) -> None:
    """page/page_size 越界一律夹紧，超大 page 不得溢出 SQLite INTEGER。"""
    db = setup_test_db
    monkeypatch.setattr(routes, "get_memory_manager", lambda: _FakeMM(db))

    result = routes.list_archived_memories(page=0, page_size=500)

    assert result["page"] == 1
    assert result["page_size"] == 100
    assert result["offset"] == 0

    huge = routes.list_archived_memories(page=10**30, page_size=20)
    assert huge["page"] == routes._ARCHIVED_MAX_PAGE
    assert huge["items"] == []
