"""Tail demotion 单元测试（v7 P0-5 补测 + P0-4 轮次语义）。"""

from __future__ import annotations

import pytest

from backend.chat.tail_demotion import (
    DEFAULT_KEEP_HEAD_CHARS,
    DEFAULT_RECOVERY_HINT,
    DEFAULT_STALE_ROUNDS_THRESHOLD,
    DemotionConfig,
    _count_rounds_from_tail,
    _extract_tool_name,
    demote_stale_tail_tools,
)

pytestmark = pytest.mark.unit


def _msg(role: str, content: str, tool_call_id: str = ""):
    msg = {"role": role, "content": content}
    if tool_call_id:
        msg["tool_call_id"] = tool_call_id
    return msg


def test_count_rounds_from_tail_empty():
    assert _count_rounds_from_tail([]) == []


def test_count_rounds_from_tail_single_user():
    msgs = [_msg("user", "hello")]
    rounds = _count_rounds_from_tail(msgs)
    # 单条 user 消息，无 assistant → 轮次 0
    assert rounds == [0]


def test_count_rounds_from_tail_with_assistant():
    msgs = [
        _msg("user", "q1"),
        _msg("assistant", "a1"),
        _msg("user", "q2"),
        _msg("assistant", "a2"),
    ]
    rounds = _count_rounds_from_tail(msgs)
    # 从尾部数：a2 触发 round+1=1, q2=1, a1 触发 round+1=2, q1=2
    assert rounds == [2, 2, 1, 1]


def test_extract_tool_name_from_tool_call_id():
    msg = _msg("tool", "result", tool_call_id="bash_call_abc123")
    assert _extract_tool_name(msg) == "bash"


def test_extract_tool_name_short_id():
    msg = _msg("tool", "result", tool_call_id="read_file")
    # "read_file" 有 1 个下划线 → 2 段 → 取第一段 "read"
    assert _extract_tool_name(msg) == "read"


def test_extract_tool_name_empty():
    msg = _msg("user", "hello")
    assert _extract_tool_name(msg) == ""


def test_demotion_config_defaults():
    config = DemotionConfig()
    assert config.stale_rounds_threshold == DEFAULT_STALE_ROUNDS_THRESHOLD
    assert config.keep_head_chars == DEFAULT_KEEP_HEAD_CHARS
    assert config.recovery_hint == DEFAULT_RECOVERY_HINT


def test_demote_stale_tail_tools_empty():
    result, saved = demote_stale_tail_tools([], tail_start=0)
    assert result == []
    assert saved == 0


def test_demote_stale_tail_tools_no_stale():
    msgs = [
        _msg("user", "q"),
        _msg("assistant", "a"),
    ]
    result, saved = demote_stale_tail_tools(msgs, tail_start=0)
    assert len(result) == 2
    # 无工具消息，无节省
    assert saved == 0


def test_recovery_hint_mentions_tools():
    # v7 P0-2 更新后的 hint 应提及 read_spill 或 session_search
    assert "read_spill" in DEFAULT_RECOVERY_HINT or "session_search" in DEFAULT_RECOVERY_HINT


# ── P0-4: 年龄语义 = 距最新 assistant 的轮数 ─────────────────────────────────


def _round_messages(rounds: int):
    msgs = [{"role": "user", "content": "start"}]
    for r in range(rounds):
        msgs.append(
            {
                "role": "assistant",
                "content": f"assistant {r}",
                "tool_calls": [
                    {
                        "id": f"call_{r}",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"},
                    }
                ],
            }
        )
        msgs.append(
            {
                "role": "tool",
                "tool_call_id": f"call_{r}",
                "content": f"tool output {r} " + "x" * 500,
            }
        )
    return msgs


def test_recent_tool_results_are_not_demoted():
    msgs = _round_messages(4)
    out, saved = demote_stale_tail_tools(msgs, tail_start=0)
    assert saved == 0
    assert out == msgs


def test_only_tools_older_than_threshold_are_demoted():
    msgs = _round_messages(10)
    out, saved = demote_stale_tail_tools(msgs, tail_start=0)
    assert saved > 0
    tools = [m for m in out if m.get("role") == "tool"]
    # 10 轮中年龄 ≤6 的 7 条保留原文（含最新一轮），更早的 3 条被折叠
    assert sum("输出已折叠" in m["content"] for m in tools) == 3
    assert "x" * 500 in tools[-1]["content"]
    # assistant tool_calls 不动（保持 tool pairing）
    assistants = [m for m in out if m.get("role") == "assistant"]
    assert all(m.get("tool_calls") for m in assistants)
