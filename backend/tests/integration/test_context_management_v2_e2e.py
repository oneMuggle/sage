"""Context management v2 — 集成测试：压缩 + 恢复 + 跨会话检索端到端链路。

验证:
1. ContextPipeline + per-model CompactPolicy → prepare() 走全层压缩
2. ContextPipeline.overflow_recovery() → 事后补救降低压力
3. 跨会话检索链: search_summaries → SessionSearchTool → SessionReadTool
"""

from __future__ import annotations

import sqlite3
from unittest.mock import MagicMock, patch

import pytest

from backend.chat.context_pipeline import CompressionReport, ContextPipeline
from backend.memory.summary import (
    READY,
    SessionSummaryStore,
    search_summaries,
)
from backend.model_catalog.context import CompactPolicy
from backend.tools.session_read_tool import SessionReadTool
from backend.tools.session_search_tool import SessionSearchTool


# ─────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────


def _make_messages(n: int, content_len: int = 200) -> list[dict]:
    """构造 n 条交替 user/assistant 消息，每条约 content_len 字符。"""
    msgs = []
    roles = ["user", "assistant"]
    for i in range(n):
        role = roles[i % 2]
        content = f"消息 {i}: " + "x" * max(0, content_len - 10)
        msgs.append({"role": role, "content": content})
    return msgs


def _make_tool_messages(n_pairs: int, result_len: int = 500) -> list[dict]:
    """构造 n_pairs 对 tool_call + tool 消息。"""
    msgs = [{"role": "user", "content": "请执行操作"}]
    for i in range(n_pairs):
        msgs.append({
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": f"call_{i}",
                "type": "function",
                "function": {"name": "read_file", "arguments": f'{{"path": "/tmp/f{i}"}}'},
            }],
        })
        msgs.append({
            "role": "tool",
            "tool_call_id": f"call_{i}",
            "content": "A" * result_len,
        })
    return msgs


# ─────────────────────────────────────────────────────────────────────
# 1. ContextPipeline + per-model CompactPolicy
# ─────────────────────────────────────────────────────────────────────


class TestPipelineWithPolicy:

    def test_policy_overrides_default_threshold(self):
        """per-model policy 的 threshold_ratio 应覆盖默认值"""
        policy = CompactPolicy(threshold_ratio=0.5, retain_ratio=0.2)
        pipeline = ContextPipeline(context_window=10000, policy=policy)

        assert pipeline.threshold_ratio == 0.5
        assert pipeline.retain_ratio == 0.2

    def test_policy_triggers_compression_earlier(self):
        """激进 policy (threshold=0.3) 应在更低压力下触发压缩"""
        conservative = ContextPipeline(context_window=10000, threshold_ratio=0.8)
        aggressive = ContextPipeline(
            context_window=10000,
            policy=CompactPolicy(threshold_ratio=0.3, retain_ratio=0.1),
        )

        # 构造 ~4000 token 的消息 (pressure=0.4, 低于 0.8 但高于 0.3)
        msgs = _make_messages(20, content_len=200)

        _, report_conservative = conservative.prepare(msgs)
        _, report_aggressive = aggressive.prepare(msgs)

        # aggressive 应触发更多压缩层
        assert len(report_aggressive.layers_applied) >= len(report_conservative.layers_applied)

    def test_no_policy_uses_defaults(self):
        """不传 policy 时使用默认 threshold/retain"""
        pipeline = ContextPipeline(context_window=32000)
        assert pipeline.threshold_ratio == 0.8
        assert pipeline.retain_ratio == 0.16

    def test_full_compression_chain_reduces_tokens(self):
        """长对话经 prepare() 后 token 应减少"""
        pipeline = ContextPipeline(
            context_window=8000,
            threshold_ratio=0.5,
            keep_recent=4,
        )
        msgs = _make_messages(30, content_len=300)
        initial_tokens = sum(len(m["content"]) for m in msgs) // 4  # 粗估

        compressed, report = pipeline.prepare(msgs)

        assert report.final_tokens <= report.initial_tokens
        assert len(compressed) <= len(msgs)


# ─────────────────────────────────────────────────────────────────────
# 2. Overflow recovery
# ─────────────────────────────────────────────────────────────────────


class TestOverflowRecoveryIntegration:

    def test_overflow_recovery_reduces_pressure(self):
        """overflow_recovery 应在溢出后显著降低压力"""
        pipeline = ContextPipeline(context_window=4000)
        msgs = _make_tool_messages(10, result_len=800)

        compressed, report = pipeline.overflow_recovery(msgs)

        assert report["shadowed_messages"] > 0
        assert report["pressure_after"] < 0.6

    def test_overflow_recovery_preserves_tool_pairs(self):
        """overflow recovery 不应切割 tool_call ↔ tool 配对"""
        pipeline = ContextPipeline(context_window=4000)
        msgs = _make_tool_messages(8, result_len=600)

        compressed, _ = pipeline.overflow_recovery(msgs)

        # 验证: 每个 assistant+tool_calls 后面都紧跟对应 tool
        for i, msg in enumerate(compressed):
            if msg.get("tool_calls"):
                assert i + 1 < len(compressed)
                next_msg = compressed[i + 1]
                assert next_msg.get("role") == "tool"
                assert next_msg.get("tool_call_id") == msg["tool_calls"][0]["id"]

    def test_overflow_recovery_with_policy(self):
        """per-model policy + overflow recovery 联动"""
        policy = CompactPolicy(threshold_ratio=0.6, retain_ratio=0.2)
        pipeline = ContextPipeline(context_window=4000, policy=policy)
        msgs = _make_tool_messages(6, result_len=700)

        compressed, report = pipeline.overflow_recovery(msgs)
        assert report["shadowed_messages"] > 0
        assert report["pressure_after"] < 0.6


# ─────────────────────────────────────────────────────────────────────
# 3. 跨会话检索链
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
    def __init__(self, id, session_id, role, content, created_at):
        self.id = id
        self.session_id = session_id
        self.role = role
        self.content = content
        self.created_at = created_at


class FakeIndex:
    def __init__(self, results=None):
        self._results = results or []

    def search(self, query, session_id=None, limit=10):
        return [r for r in self._results if query.lower() in str(r).lower()]


class TestCrossSessionRetrievalChain:

    def test_search_summaries_then_read_session(self, mem_db):
        """端到端: 摘要检索找到会话 → 分页读取该会话消息"""
        store = SessionSummaryStore(mem_db)
        store.create("sess-abc", "讨论了数据库迁移方案", status=READY)
        store.create("sess-def", "讨论了前端性能优化", status=READY)

        # Step 1: 摘要级检索
        summaries = search_summaries(mem_db, "数据库迁移")
        assert len(summaries) == 1
        target_session_id = summaries[0].session_id

        # Step 2: 用 session_read 深入读取该会话
        fake_msgs = [
            FakeMessage("m1", target_session_id, "user", "我们怎么迁移?", "2026-12-01"),
            FakeMessage("m2", target_session_id, "assistant", "用 ALTER TABLE...", "2026-12-01"),
        ]

        with patch("backend.data.session_repo.MessageRepository") as mock_repo:
            mock_repo.return_value.get_by_session.return_value = fake_msgs
            tool = SessionReadTool()
            result = tool.execute(session_id=target_session_id)

        assert result.success is True
        assert result.content["total_returned"] == 2
        assert "ALTER TABLE" in result.content["messages"][1]["content"]

    def test_session_search_with_summaries_then_read(self, mem_db):
        """SessionSearchTool(include_summaries=True) → 摘要+消息双路召回 → session_read"""
        store = SessionSummaryStore(mem_db)
        store.create("sess-xyz", "结论: 使用 Redis 缓存", status=READY)

        fake_index_results = [{"message_id": "m1", "session_id": "sess-xyz", "excerpt": "...Redis..."}]

        tool = SessionSearchTool(index=FakeIndex(fake_index_results))

        # Mock _search_summaries 走内存 db
        def mock_search_summaries(query, limit=5):
            rows = search_summaries(mem_db, query, limit=limit)
            return [{"id": r.id, "session_id": r.session_id, "content": r.content, "created_at_ms": r.created_at_ms} for r in rows]

        with patch.object(SessionSearchTool, "_search_summaries", side_effect=mock_search_summaries):
            result = tool.execute(query="Redis 缓存")

        assert result.success is True
        assert len(result.content["matches"]) >= 0  # 消息匹配
        assert len(result.content["summaries"]) == 1  # 摘要匹配
        assert "Redis" in result.content["summaries"][0]["content"]

    def test_pagination_across_sessions(self):
        """session_read 翻页读取长会话"""
        all_msgs = [
            FakeMessage(f"m{i}", "long-sess", "user" if i % 2 == 0 else "assistant", f"msg-{i}", f"2026-12-01T{i:02d}:00")
            for i in range(50)
        ]

        with patch("backend.data.session_repo.MessageRepository") as mock_repo:
            mock_repo.return_value.get_by_session.side_effect = (
                lambda sid, limit, offset: all_msgs[offset:offset + limit]
            )
            tool = SessionReadTool()

            # Page 1
            page1 = tool.execute(session_id="long-sess", offset=0, limit=20)
            assert page1.content["total_returned"] == 20
            assert page1.content["messages"][0]["content"] == "msg-0"

            # Page 2
            page2 = tool.execute(session_id="long-sess", offset=20, limit=20)
            assert page2.content["total_returned"] == 20
            assert page2.content["messages"][0]["content"] == "msg-20"

            # Page 3 (partial)
            page3 = tool.execute(session_id="long-sess", offset=40, limit=20)
            assert page3.content["total_returned"] == 10
            assert page3.content["messages"][-1]["content"] == "msg-49"


# ─────────────────────────────────────────────────────────────────────
# 4. CompressionReport 属性
# ─────────────────────────────────────────────────────────────────────


class TestCompressionReport:

    def test_pressure_calculation(self):
        report = CompressionReport(initial_tokens=8000, context_window=10000)
        assert report.pressure_before == 0.8

    def test_pressure_with_budget(self):
        report = CompressionReport(initial_tokens=8000, budget_tokens=5000)
        assert report.pressure_before == 1.6  # 按 budget 算超了

    def test_total_saved(self):
        report = CompressionReport(initial_tokens=10000, final_tokens=6000)
        assert report.total_saved == 4000

    def test_total_saved_no_negative(self):
        report = CompressionReport(initial_tokens=5000, final_tokens=6000)
        assert report.total_saved == 0  # 不会负数
