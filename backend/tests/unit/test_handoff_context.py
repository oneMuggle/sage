"""父任务 → 子代理交接摘要（P2）。"""

from __future__ import annotations

from backend.orchestration.handoff_context import (
    build_handoff_context,
    build_handoff_for_parent,
)


def test_handoff_keeps_user_verbatim_and_identifiers():
    messages = [
        {"role": "user", "content": "修复 PR #3501 里 spill://abc/def.txt 的问题"},
        {"role": "assistant", "content": "我先读 backend/chat/spill.py"},
        {"role": "user", "content": "改完跑 pytest backend/tests/unit/chat"},
    ]
    handoff = build_handoff_context(messages)
    assert "来自父任务对话" in handoff
    assert "改完跑 pytest" in handoff
    assert "#3501" in handoff
    assert "spill://abc/def.txt" in handoff


def test_handoff_empty_messages_returns_empty():
    assert build_handoff_context([]) == ""


def test_handoff_caps_length():
    messages = [{"role": "user", "content": "x" * 5000}]
    assert len(build_handoff_context(messages, max_chars=300)) <= 300


def test_handoff_for_parent_uses_parent_history():
    histories = {
        "p1": [{"role": "user", "content": "目标：修 hook"}],
        "c1": [],
    }
    handoff = build_handoff_for_parent(histories, "p1")
    assert "修 hook" in handoff
    assert build_handoff_for_parent(histories, "missing") == ""
    assert build_handoff_for_parent(histories, None) == ""
