"""Task 3: /memory/summaries/recent 返回有摘要的会话列表与总数。"""
from __future__ import annotations

from typing import Any

import pytest

from backend.api import legacy_memory_list_routes as routes
from backend.tests.conftest import ensure_session


class _FakeStore:
    def __init__(self, db: Any) -> None:
        self.db = db


class _FakeMM:
    def __init__(self, db: Any) -> None:
        self.summary_store = _FakeStore(db)


def test_lists_recent_sessions(monkeypatch: pytest.MonkeyPatch, setup_test_db) -> None:
    db = setup_test_db
    ensure_session(db, "s1", title="第一个会话")
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO session_summaries (id, session_id, content, created_at_ms, updated_at_ms, status)"
        " VALUES (?,?,?,?,?,?)",
        ["a", "s1", "摘要一", 1000, 1000, "ready"],
    )
    conn.execute(
        "INSERT INTO session_summaries (id, session_id, content, created_at_ms, updated_at_ms, status)"
        " VALUES (?,?,?,?,?,?)",
        ["b", "s1", "摘要二", 2000, 2000, "ready"],
    )
    # FAILED 行不参与统计（READY-only 口径）
    conn.execute(
        "INSERT INTO session_summaries (id, session_id, content, created_at_ms, updated_at_ms, status, error_message)"
        " VALUES (?,?,?,?,?,?,?)",
        ["c", "s1", "", 3000, 3000, "failed", "llm error"],
    )
    conn.commit()
    monkeypatch.setattr(routes, "get_memory_manager", lambda: _FakeMM(db))

    result = routes.list_recent_summary_sessions(limit=10)

    assert result["total_sessions"] == 1
    assert result["total_summaries"] == 2
    assert result["items"][0]["session_id"] == "s1"
    assert result["items"][0]["title"] == "第一个会话"
    assert result["items"][0]["summary_count"] == 2
    assert result["items"][0]["latest_content"] == "摘要二"
