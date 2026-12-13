"""Context management v2 — 跨会话检索 + 分页读取单元测试。

覆盖:
- ``search_summaries()`` (backend/memory/summary.py)
- ``SessionReadTool`` (backend/tools/session_read_tool.py)
- ``SessionSearchTool`` include_summaries 参数 (v2 增量)
"""

from __future__ import annotations

import sqlite3
from unittest.mock import MagicMock, patch

import pytest

from backend.memory.summary import (
    FAILED,
    PENDING,
    READY,
    SessionSummaryStore,
    search_summaries,
)
from backend.tools.session_read_tool import SessionReadTool
from backend.tools.session_search_tool import SessionSearchTool, _as_bool

# ─────────────────────────────────────────────────────────────────────
# Fixtures
# ─────────────────────────────────────────────────────────────────────


@pytest.fixture()
def mem_db():
    """内存 SQLite，建 session_summaries 表"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE session_summaries (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            source_turn_id TEXT,
            content TEXT NOT NULL,
            created_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending','ready','failed')),
            error_message TEXT
        )
        """
    )
    conn.commit()

    db = MagicMock()
    db.get_connection.return_value = conn
    return db


class FakeMessage:
    def __init__(self, id: str, session_id: str, role: str, content: str, created_at: str):
        self.id = id
        self.session_id = session_id
        self.role = role
        self.content = content
        self.created_at = created_at


class FakeMessageRepo:
    def __init__(self, messages):
        self._messages = messages

    def get_by_session(self, session_id, limit=100, offset=0):
        matched = [m for m in self._messages if m.session_id == session_id]
        return matched[offset:offset + limit]


# ─────────────────────────────────────────────────────────────────────
# search_summaries
# ─────────────────────────────────────────────────────────────────────


class TestSearchSummaries:

    def test_empty_query_returns_empty(self, mem_db):
        assert search_summaries(mem_db, "") == []
        assert search_summaries(mem_db, "   ") == []

    def test_none_query_returns_empty(self, mem_db):
        assert search_summaries(mem_db, None) == []

    def test_ready_rows_matched_by_like(self, mem_db):
        store = SessionSummaryStore(mem_db)
        store.create("s1", "讨论了上下文管理方案", status=READY)
        store.create("s2", "讨论了数据库优化", status=READY)
        store.create("s3", "无关内容", status=READY)

        results = search_summaries(mem_db, "上下文管理")
        assert len(results) == 1
        assert results[0].session_id == "s1"

    def test_pending_and_failed_excluded_by_default(self, mem_db):
        store = SessionSummaryStore(mem_db)
        store.create("s1", "匹配内容", status=PENDING)
        store.create("s2", "匹配内容", status=FAILED, error_message="test error")
        store.create("s3", "匹配内容", status=READY)

        results = search_summaries(mem_db, "匹配")
        assert len(results) == 1
        assert results[0].session_id == "s3"

    def test_limit_clamp(self, mem_db):
        store = SessionSummaryStore(mem_db)
        for i in range(25):
            store.create(f"s{i}", f"内容 {i}", status=READY)

        results_default = search_summaries(mem_db, "内容")
        assert len(results_default) <= 5  # 默认 limit=5

        results_10 = search_summaries(mem_db, "内容", limit=10)
        assert len(results_10) <= 10

        results_30 = search_summaries(mem_db, "内容", limit=30)
        assert len(results_30) <= 20  # 上限 20

    def test_invalid_status_raises(self, mem_db):
        with pytest.raises(ValueError, match="status"):
            search_summaries(mem_db, "test", status="invalid")

    def test_percent_in_query_escaped(self, mem_db):
        store = SessionSummaryStore(mem_db)
        store.create("s1", "100% 完成", status=READY)
        store.create("s2", "50% 完成", status=READY)

        results = search_summaries(mem_db, "100%")
        assert len(results) == 1
        assert "100%" in results[0].content


# ─────────────────────────────────────────────────────────────────────
# _as_bool helper
# ─────────────────────────────────────────────────────────────────────


class TestAsBool:

    def test_native_bool(self):
        assert _as_bool(True) is True
        assert _as_bool(False) is False

    def test_string_variants(self):
        assert _as_bool("true") is True
        assert _as_bool("True") is True
        assert _as_bool("TRUE") is True
        assert _as_bool("1") is True
        assert _as_bool("yes") is True
        assert _as_bool("false") is False
        assert _as_bool("0") is False
        assert _as_bool("no") is False

    def test_int(self):
        assert _as_bool(1) is True
        assert _as_bool(0) is False

    def test_none_defaults_to_true(self):
        assert _as_bool(None) is True


# ─────────────────────────────────────────────────────────────────────
# SessionReadTool
# ─────────────────────────────────────────────────────────────────────


class TestSessionReadTool:

    def test_empty_session_id_error(self):
        tool = SessionReadTool()
        result = tool.execute(session_id="")
        assert result.success is False
        assert "不能为空" in result.error

    def test_clamp_limit(self):
        assert SessionReadTool._clamp_limit(None) == 20
        assert SessionReadTool._clamp_limit(0) == 1
        assert SessionReadTool._clamp_limit(200) == 100
        assert SessionReadTool._clamp_limit(50) == 50
        assert SessionReadTool._clamp_limit("abc") == 20

    def test_clamp_offset(self):
        assert SessionReadTool._clamp_offset(None) == 0
        assert SessionReadTool._clamp_offset(-1) == 0
        assert SessionReadTool._clamp_offset(10) == 10
        assert SessionReadTool._clamp_offset("abc") == 0

    @patch("backend.data.session_repo.MessageRepository")
    def test_success_returns_messages(self, mock_repo_cls):
        msgs = [
            FakeMessage("m1", "sess1", "user", "你好", "2026-12-01T10:00:00"),
            FakeMessage("m2", "sess1", "assistant", "你好！", "2026-12-01T10:00:01"),
        ]
        mock_repo_cls.return_value = FakeMessageRepo(msgs)

        tool = SessionReadTool()
        result = tool.execute(session_id="sess1", limit=10, offset=0)

        assert result.success is True
        assert result.content["session_id"] == "sess1"
        assert result.content["total_returned"] == 2
        assert result.content["messages"][0]["role"] == "user"
        assert result.content["messages"][1]["content"] == "你好！"

    @patch("backend.data.session_repo.MessageRepository")
    def test_empty_session(self, mock_repo_cls):
        mock_repo_cls.return_value = FakeMessageRepo([])

        tool = SessionReadTool()
        result = tool.execute(session_id="empty-sess")

        assert result.success is True
        assert result.content["total_returned"] == 0
        assert result.content["messages"] == []

    @patch("backend.data.session_repo.MessageRepository")
    def test_repo_exception(self, mock_repo_cls):
        mock_repo_cls.side_effect = RuntimeError("db error")

        tool = SessionReadTool()
        result = tool.execute(session_id="sess1")

        assert result.success is False
        assert "读取会话消息失败" in result.error

    def test_schema_has_required_fields(self):
        tool = SessionReadTool()
        schema = tool._build_schema()
        assert schema.name == "session_read"
        assert "session_id" in schema.parameters["required"]
        props = schema.parameters["properties"]
        assert "session_id" in props
        assert "offset" in props
        assert "limit" in props


# ─────────────────────────────────────────────────────────────────────
# SessionSearchTool.include_summaries (v2 增量)
# ─────────────────────────────────────────────────────────────────────


class FakeIndex:
    def __init__(self, results=None):
        self._results = results or []

    def search(self, query, session_id=None, limit=10):
        return self._results


class TestSessionSearchToolIncludeSummaries:

    def test_schema_has_include_summaries_param(self):
        tool = SessionSearchTool(index=FakeIndex())
        schema = tool._build_schema()
        assert "include_summaries" in schema.parameters["properties"]

    def test_default_includes_summaries_key(self):
        """默认 include_summaries=True，响应必须包含 summaries 字段"""
        tool = SessionSearchTool(index=FakeIndex([{"message_id": "m1"}]))
        with patch.object(SessionSearchTool, "_search_summaries", return_value=[{"id": "s1"}]):
            result = tool.execute(query="test")
        assert result.success is True
        assert "summaries" in result.content
        assert len(result.content["summaries"]) == 1

    def test_include_summaries_false_omits_search(self):
        """include_summaries=False 不触发摘要检索"""
        tool = SessionSearchTool(index=FakeIndex([{"message_id": "m1"}]))
        with patch.object(SessionSearchTool, "_search_summaries") as mock_search:
            result = tool.execute(query="test", include_summaries=False)
        mock_search.assert_not_called()
        assert result.content["summaries"] == []

    def test_both_empty_returns_zero_total(self):
        tool = SessionSearchTool(index=FakeIndex([]))
        with patch.object(SessionSearchTool, "_search_summaries", return_value=[]):
            result = tool.execute(query="test")
        assert result.content["total"] == 0
        assert result.content["matches"] == []
        assert result.content["summaries"] == []

    def test_summary_failure_does_not_block(self):
        """_search_summaries 抛异常时静默返回空列表"""
        tool = SessionSearchTool(index=FakeIndex([{"message_id": "m1"}]))
        with patch.object(SessionSearchTool, "_search_summaries", side_effect=RuntimeError("boom")):
            result = tool.execute(query="test")
        assert result.success is True
        assert result.content["summaries"] == []

    def test_string_false_disables_summaries(self):
        """LLM 传字符串 'false' 时应关闭摘要召回"""
        tool = SessionSearchTool(index=FakeIndex([{"message_id": "m1"}]))
        with patch.object(SessionSearchTool, "_search_summaries") as mock_search:
            tool.execute(query="test", include_summaries="false")
        mock_search.assert_not_called()
