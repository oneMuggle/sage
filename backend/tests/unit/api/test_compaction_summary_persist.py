"""Task 2: 压缩摘要落 session_summaries（best-effort）。"""
from __future__ import annotations

from typing import Any, List, Optional

import pytest

from backend.api import chat_session_lifecycle as lifecycle


class _FakeStore:
    def __init__(self) -> None:
        self.calls: List[dict] = []

    def create(
        self,
        session_id: str,
        content: str,
        status: str = "pending",
        source_turn_id: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> Any:
        self.calls.append(
            {
                "session_id": session_id,
                "content": content,
                "status": status,
                "source_turn_id": source_turn_id,
            }
        )
        return type("Row", (), {"id": "x"})()


class _FakeMM:
    def __init__(self, store: Optional[_FakeStore]) -> None:
        self.summary_store = store


def test_writes_ready_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _FakeStore()
    monkeypatch.setattr(lifecycle, "get_memory_manager", lambda: _FakeMM(store))
    lifecycle._record_session_summary("s1", "摘要正文", "turn-1")
    assert store.calls == [
        {
            "session_id": "s1",
            "content": "摘要正文",
            "status": "ready",
            "source_turn_id": "turn-1",
        }
    ]


def test_skips_empty_content(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _FakeStore()
    monkeypatch.setattr(lifecycle, "get_memory_manager", lambda: _FakeMM(store))
    lifecycle._record_session_summary("s1", "   ")
    assert store.calls == []


def test_swallows_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lifecycle, "get_memory_manager", lambda: _FakeMM(None))
    lifecycle._record_session_summary("s1", "摘要正文")  # 不抛
