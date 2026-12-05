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
