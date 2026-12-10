"""自动压缩前缀复用与三级降级（P1）。"""

from __future__ import annotations

import pytest

from backend.api.chat_session_lifecycle import _compact_session_messages
from backend.chat.compaction import CompactionError
from backend.core.legacy.llm_client import LLMResponse


def _messages(n=14):
    return [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i} " + "x" * 2000}
        for i in range(n)
    ]


class _OkClient:
    async def chat(self, messages):  # noqa: A002 — 与 LLMClient 接口一致
        return LLMResponse(
            content="## 目标\nok\n## 决策\n无\n## 关键事实\n无\n## 待办事项\n无"
        )


class _BadClient:
    async def chat(self, messages):
        raise CompactionError("prefix boom")


@pytest.mark.asyncio()
async def test_prefix_path_used_when_client_available():
    msgs = _messages()
    out, removed, mode = await _compact_session_messages(
        msgs,
        llm_complete=None,
        prefix_client=_OkClient(),
        keep_recent_tokens=2000,
        focus_topic=None,
    )
    assert mode == "prefix"
    assert removed > 0
    assert out[0]["role"] == "assistant"


@pytest.mark.asyncio()
async def test_prefix_failure_falls_back_to_string_path():
    async def _complete(prompt: str) -> str:
        return "## 目标\nok\n## 决策\n无\n## 关键事实\n无\n## 待办事项\n无"

    out, removed, mode = await _compact_session_messages(
        _messages(),
        llm_complete=_complete,
        prefix_client=_BadClient(),
        keep_recent_tokens=2000,
        focus_topic=None,
    )
    assert mode == "string"
    assert removed > 0


@pytest.mark.asyncio()
async def test_all_llm_paths_failure_falls_back_to_floor():
    async def _boom(prompt: str) -> str:
        raise CompactionError("llm boom")

    out, removed, mode = await _compact_session_messages(
        _messages(),
        llm_complete=_boom,
        prefix_client=None,
        keep_recent_tokens=2000,
        focus_topic=None,
    )
    assert mode == "floor"
    assert "<compaction-floor>" in out[0]["content"]


# ── P2-B: 摘要输入裁剪阶梯（Htrim / Hall） ──────────────────────────────────

_P2B_DIGEST = (
    "## 目标\nok\n## 决策\n无\n## 涉及文件与代码\n无\n## 错误与修复\n无\n"
    "## 关键事实\n无\n## 待办事项\n无\n## 当前状态与下一步\n无"
)


def _m(role, content, **extra):
    message = {"role": role, "content": content}
    message.update(extra)
    return message


def _pair(call_id, size):
    return [
        _m(
            "assistant",
            "",
            tool_calls=[
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": "t", "arguments": "{}"},
                }
            ],
        ),
        _m("tool", "x" * size, tool_call_id=call_id),
    ]


def _trim_case():
    """14 条消息；两对大工具结果都在旧部（index < cutoff 9）。"""
    msgs = [_m("user", "m0 " + "z" * 300)]
    msgs += _pair("c1", 3000)
    msgs.append(_m("assistant", "m3 " + "z" * 300))
    msgs += _pair("c4", 3000)
    msgs += [
        _m("user" if i % 2 == 0 else "assistant", "m{} ".format(i) + "z" * 300)
        for i in range(6, 14)
    ]
    return msgs


def _hall_case():
    """14 条消息；第二对大工具结果位于最近 30%（index 10/11 > cutoff 9）。"""
    msgs = [_m("user", "m0 " + "z" * 300)]
    msgs += _pair("c1", 3000)
    msgs += [
        _m("user" if i % 2 == 0 else "assistant", "m{} ".format(i) + "z" * 300)
        for i in range(2, 10)
    ]
    msgs += _pair("c10", 3000)
    return msgs


class _RecordingClient:
    def __init__(self):
        self.calls = []

    async def chat(self, messages):  # noqa: A002 — 与 LLMClient 接口一致
        self.calls.append(list(messages))
        return LLMResponse(content=_P2B_DIGEST)


async def _p2b_complete(prompt):
    return _P2B_DIGEST


@pytest.mark.asyncio()
async def test_prefix_uses_trimmed_candidate_over_input_limit(monkeypatch):
    monkeypatch.setenv("SAGE_PREFIX_COMPACT_MAX_INPUT_TOKENS", "1000")
    client = _RecordingClient()
    out, removed, mode = await _compact_session_messages(
        _trim_case(),
        None,
        client,
        40,
        None,
        admission_limit=1_000_000,
    )
    assert mode == "prefix"
    sent = client.calls[0]
    assert any(
        "[工具结果已在摘要输入中裁剪]" in str(m.get("content")) for m in sent
    )


@pytest.mark.asyncio()
async def test_prefix_uses_cleared_candidate_when_trim_insufficient(monkeypatch):
    monkeypatch.setenv("SAGE_PREFIX_COMPACT_MAX_INPUT_TOKENS", "1000")
    client = _RecordingClient()
    out, removed, mode = await _compact_session_messages(
        _hall_case(),
        None,
        client,
        40,
        None,
        admission_limit=1_000_000,
    )
    assert mode == "prefix"
    sent = client.calls[0]
    tool_contents = [
        str(m.get("content")) for m in sent if m.get("role") == "tool"
    ]
    assert tool_contents
    assert all(content == "[工具结果已在摘要输入中裁剪]" for content in tool_contents)


@pytest.mark.asyncio()
async def test_prefix_candidates_over_limit_fall_back_to_string(monkeypatch):
    monkeypatch.setenv("SAGE_PREFIX_COMPACT_MAX_INPUT_TOKENS", "100")
    client = _RecordingClient()
    out, removed, mode = await _compact_session_messages(
        _hall_case(),
        _p2b_complete,
        client,
        40,
        None,
        admission_limit=1_000_000,
    )
    assert mode == "string"
    assert client.calls == []
