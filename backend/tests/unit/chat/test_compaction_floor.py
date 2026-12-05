"""确定性压缩底座（P1）：不依赖模型保留用户原话/标识符/最近回复。"""

from __future__ import annotations

from backend.chat.compaction_floor import build_compaction_floor


def _msgs():
    return [
        {"role": "user", "content": "修复 PR #3501 里的 spill://abc/def.txt 问题"},
        {"role": "assistant", "content": "稍等，我先读 backend/chat/spill.py"},
        {"role": "tool", "tool_call_id": "c1", "content": "FileNotFoundError: spill 缺失"},
        {"role": "user", "content": "改完后跑 pytest backend/tests/unit/chat"},
        {"role": "assistant", "content": "已修改完成"},
    ]


def test_floor_keeps_recent_user_messages_verbatim():
    floor = build_compaction_floor(_msgs())
    assert "改完后跑 pytest" in floor
    assert "修复 PR #3501" in floor


def test_floor_extracts_identifiers():
    floor = build_compaction_floor(_msgs())
    assert "#3501" in floor
    assert "spill://abc/def.txt" in floor
    assert "backend/chat/spill.py" in floor
    assert "FileNotFoundError" in floor


def test_floor_respects_budgets():
    messages = [
        {"role": "user", "content": "x" * 5000},
        {"role": "user", "content": "y" * 5000},
    ]
    floor = build_compaction_floor(messages, user_budget_chars=600)
    assert len(floor) <= 1500
