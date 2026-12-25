# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""跨轮工具轨迹回放（backend/chat/tool_trace_replay.py）单元测试。

纯函数测试：步骤行 tool_calls JSON → OpenAI 兼容消息序列。
"""

import json
import os
from unittest.mock import patch

from backend.chat.tool_trace_replay import (
    DEFAULT_REPLAY_TOOL_RESULT_CHARS,
    ENV_REPLAY_TOOL_AGING,
    ENV_REPLAY_TOOL_RESULT_CHARS,
    ENV_REPLAY_TOOL_STEPS,
    compute_step_ages,
    replay_cap_for_age,
    replay_tool_aging_enabled,
    replay_tool_step,
    replay_tool_steps_enabled,
    resolve_replay_tool_result_chars,
)

# ---- replay_tool_step：配对与展开 ----


def test_replay_expands_paired_calls_to_openai_messages():
    raw = json.dumps(
        [
            {"id": "call-1", "name": "bash", "args": {"command": "ls"}, "result": "out1"},
            {"id": "call-2", "name": "read_file", "args": {"path": "a.txt"}, "result": "out2"},
        ],
        ensure_ascii=False,
    )
    msgs = replay_tool_step("", raw)
    assert len(msgs) == 3
    assert msgs[0]["role"] == "assistant"
    assert msgs[0]["content"] == ""
    assert msgs[0]["tool_calls"] == [
        {
            "id": "call-1",
            "type": "function",
            "function": {
                "name": "bash",
                "arguments": json.dumps({"command": "ls"}, ensure_ascii=False),
            },
        },
        {
            "id": "call-2",
            "type": "function",
            "function": {
                "name": "read_file",
                "arguments": json.dumps({"path": "a.txt"}, ensure_ascii=False),
            },
        },
    ]
    assert msgs[1] == {"role": "tool", "tool_call_id": "call-1", "content": "out1"}
    assert msgs[2] == {"role": "tool", "tool_call_id": "call-2", "content": "out2"}


def test_replay_preserves_assistant_content():
    raw = json.dumps([{"id": "c1", "name": "bash", "args": {}, "result": "ok"}])
    msgs = replay_tool_step("我先看下目录", raw)
    assert msgs[0]["content"] == "我先看下目录"


def test_replay_drops_unpaired_calls():
    raw = json.dumps(
        [
            {"id": "call-1", "name": "bash", "args": {}, "result": "ok"},
            {"id": "call-2", "name": "bash", "args": {}},  # 无 result → 丢弃
        ]
    )
    msgs = replay_tool_step("", raw)
    assert len(msgs) == 2
    assert [c["id"] for c in msgs[0]["tool_calls"]] == ["call-1"]


def test_replay_degrades_to_text_when_no_paired_calls():
    raw = json.dumps([{"id": "t1", "name": "bash", "args": {}}])
    assert replay_tool_step("我先看看文件", raw) == [
        {"role": "assistant", "content": "我先看看文件"}
    ]
    assert replay_tool_step("", raw) == []


def test_replay_invalid_json_degrades():
    assert replay_tool_step("文字", "not-json") == [
        {"role": "assistant", "content": "文字"}
    ]
    assert replay_tool_step("", "not-json") == []
    assert replay_tool_step("", None) == []
    assert replay_tool_step("", []) == []
    assert replay_tool_step(None, '{"not": "a list"}') == []


def test_replay_accepts_openai_style_tool_calls():
    raw = json.dumps(
        [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "bash", "arguments": '{"a": 1}'},
                "result": "ok",
            }
        ]
    )
    msgs = replay_tool_step("", raw)
    assert msgs[0]["tool_calls"][0]["function"] == {"name": "bash", "arguments": '{"a": 1}'}
    assert msgs[1] == {"role": "tool", "tool_call_id": "c1", "content": "ok"}


def test_replay_synthesizes_id_when_missing():
    raw = json.dumps([{"name": "bash", "args": {}, "result": "ok"}])
    msgs = replay_tool_step("", raw)
    call_id = msgs[0]["tool_calls"][0]["id"]
    assert call_id.startswith("replay-call-")
    assert msgs[1]["tool_call_id"] == call_id


def test_replay_synthetic_ids_unique_across_steps():
    """缺失 id 的合成 id 跨步骤行不碰撞（step_index 入 id）。"""
    raw = json.dumps([{"name": "bash", "args": {}, "result": "ok"}])
    a = replay_tool_step("", raw, step_index=0)
    b = replay_tool_step("", raw, step_index=1)
    assert a[0]["tool_calls"][0]["id"] != b[0]["tool_calls"][0]["id"]


def test_replay_dedupes_repeated_call_ids_with_seen_ids():
    """provider 跨响应复用 call id（如 call_0）→ seen_ids 去重且配对一致。"""
    raw = json.dumps([{"id": "call_0", "name": "bash", "args": {}, "result": "ok"}])
    seen = set()
    first = replay_tool_step("", raw, seen_ids=seen)
    second = replay_tool_step("", raw, seen_ids=seen)
    assert first[0]["tool_calls"][0]["id"] == "call_0"
    assert first[1]["tool_call_id"] == "call_0"
    deduped = second[0]["tool_calls"][0]["id"]
    assert deduped != "call_0"
    assert second[1]["tool_call_id"] == deduped


def test_replay_skips_calls_without_name():
    raw = json.dumps(
        [
            {"id": "c1", "args": {}, "result": "ok"},  # 无 name → 跳过
            {"id": "c2", "name": "bash", "args": {}, "result": "ok"},
        ]
    )
    msgs = replay_tool_step("", raw)
    assert [c["id"] for c in msgs[0]["tool_calls"]] == ["c2"]


# ---- 截断 ----


def test_replay_caps_long_result_head_and_tail():
    long_result = "H" * 5000 + "T" * 5000
    raw = json.dumps([{"id": "c1", "name": "bash", "args": {}, "result": long_result}])
    msgs = replay_tool_step("", raw, max_result_chars=200)
    content = msgs[1]["content"]
    assert "工具结果已截断：原长 10000 字符" in content
    assert content.startswith("H")
    assert content.endswith("T")
    assert len(content) <= 200  # 含截断标记在内不超过上限


def test_replay_cap_zero_means_unlimited():
    long_result = "x" * 5000
    raw = json.dumps([{"id": "c1", "name": "bash", "args": {}, "result": long_result}])
    msgs = replay_tool_step("", raw, max_result_chars=0)
    assert msgs[1]["content"] == long_result


def test_replay_short_result_untouched():
    raw = json.dumps([{"id": "c1", "name": "bash", "args": {}, "result": "short"}])
    assert replay_tool_step("", raw)[1]["content"] == "short"


# ---- env 开关与上限 ----


def test_flag_default_on_and_env_off():
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop(ENV_REPLAY_TOOL_STEPS, None)
        assert replay_tool_steps_enabled() is True
    with patch.dict(os.environ, {ENV_REPLAY_TOOL_STEPS: "0"}):
        assert replay_tool_steps_enabled() is False
    with patch.dict(os.environ, {ENV_REPLAY_TOOL_STEPS: "off"}):
        assert replay_tool_steps_enabled() is False
    with patch.dict(os.environ, {ENV_REPLAY_TOOL_STEPS: "FALSE"}):
        assert replay_tool_steps_enabled() is False
    with patch.dict(os.environ, {ENV_REPLAY_TOOL_STEPS: "1"}):
        assert replay_tool_steps_enabled() is True


def test_result_chars_env_parsing():
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop(ENV_REPLAY_TOOL_RESULT_CHARS, None)
        assert resolve_replay_tool_result_chars() == DEFAULT_REPLAY_TOOL_RESULT_CHARS
    with patch.dict(os.environ, {ENV_REPLAY_TOOL_RESULT_CHARS: "4000"}):
        assert resolve_replay_tool_result_chars() == 4000
    with patch.dict(os.environ, {ENV_REPLAY_TOOL_RESULT_CHARS: "bad"}):
        assert resolve_replay_tool_result_chars() == DEFAULT_REPLAY_TOOL_RESULT_CHARS
    with patch.dict(os.environ, {ENV_REPLAY_TOOL_RESULT_CHARS: "50"}):
        assert resolve_replay_tool_result_chars() == 100  # 正值下限
    with patch.dict(os.environ, {ENV_REPLAY_TOOL_RESULT_CHARS: "0"}):
        assert resolve_replay_tool_result_chars() == 0  # 不截断


# ---- 按龄降级 ----


def test_replay_aging_tiers():
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop(ENV_REPLAY_TOOL_AGING, None)
        assert replay_cap_for_age(2000, 0) == 2000
        assert replay_cap_for_age(2000, 1) == 1000
        assert replay_cap_for_age(2000, 2) == 400
        assert replay_cap_for_age(2000, 9) == 400
        # 基础上限 0（不截断）→ 所有龄都不截断
        assert replay_cap_for_age(0, 3) == 0
        # 降级档下限 100 且不超过基础上限
        assert replay_cap_for_age(100, 0) == 100
        assert replay_cap_for_age(100, 2) == 100


def test_replay_aging_env_flag_off_uses_base_cap():
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop(ENV_REPLAY_TOOL_AGING, None)
        assert replay_tool_aging_enabled() is True
    with patch.dict(os.environ, {ENV_REPLAY_TOOL_AGING: "0"}):
        assert replay_tool_aging_enabled() is False
        assert replay_cap_for_age(2000, 2) == 2000
    with patch.dict(os.environ, {ENV_REPLAY_TOOL_AGING: "off"}):
        assert replay_cap_for_age(2000, 1) == 2000


def test_replay_aged_marker_wording():
    long_result = "H" * 5000 + "T" * 5000
    raw = json.dumps([{"id": "c1", "name": "bash", "args": {}, "result": long_result}])
    msgs = replay_tool_step("", raw, max_result_chars=200, aged=True)
    content = msgs[1]["content"]
    assert "早期工具结果已降级：原长 10000 字符" in content
    assert len(content) <= 200
    normal = replay_tool_step("", raw, max_result_chars=200)
    assert "工具结果已截断：原长 10000 字符" in normal[1]["content"]


def test_compute_step_ages():
    # 序列：user, step, assistant, user, step, step, assistant
    entries = [
        ("user", False),
        ("assistant", True),
        ("assistant", False),
        ("user", False),
        ("assistant", True),
        ("assistant", True),
        ("assistant", False),
    ]
    assert compute_step_ages(entries) == [1, 0, 0]
    assert compute_step_ages([]) == []
