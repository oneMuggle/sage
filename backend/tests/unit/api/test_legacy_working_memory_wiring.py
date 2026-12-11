"""Task 1: 主聊天流把一轮对话写入工作记忆并在超阈值时触发压缩。"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import pytest

from backend.api import chat_memory_wiring as wiring


class _FakeWorking:
    def __init__(self) -> None:
        self.messages: List[Dict[str, Any]] = []
        self.total_tokens = 0

    def total_tokens_for(self, session_id: str) -> int:
        return self.total_tokens

    def get_context(self, session_id: str = None, limit: int = None, segment_id: int = None):
        if limit is None:
            return list(self.messages)
        return list(self.messages[-limit:])


class _FakeManager:
    def __init__(self) -> None:
        self.working = _FakeWorking()
        self.consolidated: List[str] = []

    def add_to_working(
        self,
        role: str,
        content: str,
        session_id: str = None,
        segment_id: int = 0,
    ) -> None:
        self.working.messages.append(
            {
                "role": role,
                "content": content,
                "session_id": session_id,
                "segment_id": segment_id,
            }
        )

    async def consolidate(self, session_id: str = None) -> None:
        self.consolidated.append(session_id or "")


@pytest.fixture()
def fake_manager(monkeypatch: pytest.MonkeyPatch) -> _FakeManager:
    mgr = _FakeManager()
    monkeypatch.setattr(wiring, "get_memory_manager", lambda: mgr)
    monkeypatch.setattr(
        wiring,
        "MessageRepository",
        lambda: type(
            "_Repo", (), {"get_active_segment_id": lambda self, sid: 7}
        )(),
    )
    return mgr


def test_records_user_and_assistant_messages(fake_manager: _FakeManager) -> None:
    asyncio.run(
        wiring.record_legacy_working_memory("req", "s1", "用户消息", "助手回复")
    )
    assert [(m["role"], m["content"]) for m in fake_manager.working.messages] == [
        ("user", "用户消息"),
        ("assistant", "助手回复"),
    ]
    assert all(m["segment_id"] == 7 for m in fake_manager.working.messages)


def test_consolidates_only_above_threshold(fake_manager: _FakeManager) -> None:
    fake_manager.working.total_tokens = 2999
    asyncio.run(wiring.record_legacy_working_memory("req", "s1", "u", "a"))
    assert fake_manager.consolidated == []

    fake_manager.working.total_tokens = 3001
    asyncio.run(wiring.record_legacy_working_memory("req", "s1", "u2", "a2"))
    assert fake_manager.consolidated == ["s1"]


def test_duplicate_retry_pair_is_skipped(fake_manager: _FakeManager) -> None:
    """重新生成/重试时尾部同一 user+assistant 对不重复写入。"""
    fake_manager.working.messages.extend(
        [
            {"role": "user", "content": "用户消息", "session_id": "s1", "segment_id": 7},
            {"role": "assistant", "content": "助手回复", "session_id": "s1", "segment_id": 7},
        ]
    )
    asyncio.run(
        wiring.record_legacy_working_memory("req", "s1", "用户消息", "助手回复")
    )
    assert len(fake_manager.working.messages) == 2
    assert fake_manager.consolidated == []


def test_errors_are_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(wiring, "get_memory_manager", _boom)
    asyncio.run(
        wiring.record_legacy_working_memory("req", "s1", "u", "a")
    )  # 不抛
