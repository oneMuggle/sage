"""2026-12-11 审查 MEDIUM 修复：主聊天流记忆接线端到端。

覆盖两条此前只有单测的接线：
- 工作记忆超阈值 → ConsolidationPipeline → session_summaries(READY) + 清空；
- _persist_compaction → record_session_summary 调用。
"""
from __future__ import annotations

import pytest

from backend.api import chat_memory_wiring as wiring, chat_session_lifecycle as lifecycle
from backend.data.session_repo import Message as DbMessage
from backend.memory.episodic import EpisodicMemory
from backend.memory.manager import MemoryManager
from backend.memory.semantic import SemanticMemory
from backend.memory.summary import SessionSummaryStore
from backend.memory.working import WorkingMemory
from backend.tests.conftest import ensure_session


def _build_manager(db) -> MemoryManager:
    return MemoryManager(
        working=WorkingMemory(max_size=200, max_tokens=100000, db=db),
        episodic=EpisodicMemory(db=db),
        semantic=SemanticMemory(db=db),
        summary_store=SessionSummaryStore(db),
    )


async def test_working_memory_overflow_writes_ready_summary(
    monkeypatch: pytest.MonkeyPatch, setup_test_db
) -> None:
    db = setup_test_db
    ensure_session(db, "s1")
    manager = _build_manager(db)
    filler = "记忆上下文填充内容" * 40  # 每条约 280 token
    for _ in range(15):
        manager.add_to_working("user", filler, session_id="s1")
    assert manager.working.total_tokens_for("s1") > 3000

    monkeypatch.setattr(wiring, "get_memory_manager", lambda: manager)
    await wiring.record_legacy_working_memory("req", "s1", "继续", "好的")

    rows = db.get_connection().execute(
        "SELECT session_id, status FROM session_summaries"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["session_id"] == "s1"
    assert rows[0]["status"] == "ready"
    assert manager.working.total_tokens_for("s1") == 0


def test_persist_compaction_calls_record_session_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []
    monkeypatch.setattr(
        lifecycle,
        "record_session_summary",
        lambda session_id, content, source_turn_id=None: calls.append(
            (session_id, content, source_turn_id)
        ),
    )

    class _Repo:
        def replace_prefix_with_continuation(self, session_id, stale_ids, continuation):
            return None

    monkeypatch.setattr(lifecycle, "MessageRepository", lambda: _Repo())
    messages = [
        DbMessage(id="m1", session_id="s1", role="user", content="旧消息", created_at=1000)
    ]
    lifecycle._persist_compaction(
        "s1",
        messages,
        [{"role": "user", "content": "压缩摘要正文"}],
        removed_count=1,
    )

    assert len(calls) == 1
    assert calls[0][0] == "s1"
    assert calls[0][1] == "压缩摘要正文"
