"""P2-B: 摘要输入裁剪阶梯（Htrim / Hall）。"""

from __future__ import annotations

from types import SimpleNamespace

from backend.chat.summary_input_trim import (
    TRIMMED_TOOL_PLACEHOLDER,
    clear_all_tool_results,
    trim_tool_results,
)


def _msgs():
    return [
        {"role": "user", "content": "q0"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c0"}]},
        {"role": "tool", "tool_call_id": "c0", "content": "x" * 5000},
        {"role": "assistant", "content": "a1"},
        {"role": "tool", "tool_call_id": "c1", "content": "y" * 5000},
        {"role": "user", "content": "q2"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2"}]},
        {"role": "tool", "tool_call_id": "c2", "content": "z" * 5000},
        {"role": "user", "content": "q3"},
        {"role": "tool", "tool_call_id": "c3", "content": "w" * 5000},
    ]


def test_trim_replaces_old_tool_results_keeps_recent():
    trimmed = trim_tool_results(_msgs(), retain_recent_ratio=0.3)
    # cutoff = int(10 * 0.7) = 7：index 2 是旧 tool → 占位；index 9 保留
    assert trimmed[2]["content"] == TRIMMED_TOOL_PLACEHOLDER
    assert trimmed[9]["content"] == "w" * 5000
    assert [m["role"] for m in trimmed] == [m["role"] for m in _msgs()]
    assert trimmed[2]["tool_call_id"] == "c0"
    # 原列表不被修改
    assert _msgs()[2]["content"] == "x" * 5000


def test_clear_all_replaces_every_tool_result():
    cleared = clear_all_tool_results(_msgs())
    for msg in cleared:
        if msg["role"] == "tool":
            assert msg["content"] == TRIMMED_TOOL_PLACEHOLDER
    assert cleared[0]["content"] == "q0"
    assert cleared[1]["tool_calls"][0]["id"] == "c0"


def test_orm_rows_converted_to_dicts():
    rows = [
        SimpleNamespace(role="user", content="q"),
        SimpleNamespace(
            role="tool", content="x" * 100, tool_call_id="c1", tool_calls=None
        ),
    ]
    trimmed = trim_tool_results(rows, retain_recent_ratio=0.0)
    assert trimmed[1]["content"] == TRIMMED_TOOL_PLACEHOLDER
    assert trimmed[1]["tool_call_id"] == "c1"


def test_retain_zero_replaces_all_tool_results():
    trimmed = trim_tool_results(_msgs(), retain_recent_ratio=0.0)
    tool_contents = [m["content"] for m in trimmed if m["role"] == "tool"]
    assert all(content == TRIMMED_TOOL_PLACEHOLDER for content in tool_contents)
