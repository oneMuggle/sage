"""摘要 transcript 包含工具往返（P0-5）。"""

from __future__ import annotations

from backend.chat.compaction import build_compaction_prompt
from backend.chat.compaction_support import summary_messages_for_compaction


def _tool_messages():
    return [
        {"role": "user", "content": "read the file"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": '{"path": "src/app.py"}',
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "def main():\n    pass"},
    ]


def test_prompt_includes_tool_call_and_result_context():
    prompt = build_compaction_prompt(_tool_messages())
    assert "[tool_call:read_file]" in prompt
    assert "src/app.py" in prompt
    assert "[tool]: def main" in prompt


def test_prompt_caps_long_tool_results():
    messages = [{"role": "tool", "tool_call_id": "c1", "content": "A" * 5000}]
    prompt = build_compaction_prompt(messages)
    assert "A" * 5000 not in prompt
    assert "truncated" in prompt


def test_prefix_summary_messages_preserve_tool_pairing():
    rendered = summary_messages_for_compaction(_tool_messages())
    assert rendered[1]["tool_calls"][0]["id"] == "c1"
    assert rendered[2]["tool_call_id"] == "c1"
    assert rendered[2]["role"] == "tool"
