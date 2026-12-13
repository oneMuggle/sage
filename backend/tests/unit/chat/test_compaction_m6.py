"""M6: KV cache 复用压缩调用单元测试。

覆盖：
- ``compact_messages_with_prefix`` 用 ``llm_client.chat()`` 发原始消息前缀；
- LLM 返回空摘要 → ``CompactionError``；
- LLM 调用异常 → ``CompactionError``（包装原异常）；
- ``ContextPipeline.prepare_async(llm_client=...)`` 走 prefix 路径；
- ``ContextPipeline.prepare_async()``（无 llm_client）仍走旧路径。

pipeline 层用例统一传 ``preserve_structure=True``：跳过 sliding_window，
让 LLM 摘要层拿到完整历史。否则 sliding_window 先把历史裁到
``keep_recent`` 条 + 1 条截断说明，LLM 层只剩"截断说明"一条可摘要——
P1-3 校验（摘要必须比被替换内容小）会正确地拒绝这种退化压缩。
"""

from __future__ import annotations

from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.chat.compaction import (
    COMPACTION_INSTRUCTION_ZH,
    CompactionError,
    compact_messages_with_prefix,
)
from backend.chat.context_pipeline import ContextPipeline

# ── fixtures ─────────────────────────────────────────────────────────────────


def _paired_messages(n: int) -> List[Dict[str, Any]]:
    """构造 n 条 user/assistant 交替消息（内容足够长以通过 P1-3 校验）。"""
    return [
        {"role": "user" if i % 2 == 0 else "assistant",
         "content": f"这是一条用于测试压缩的消息内容编号{i}，包含了足够的上下文信息。"}
        for i in range(n)
    ]


def _make_llm_client(response_content: str = "摘要内容") -> MagicMock:
    """构造带 ``chat`` 方法的 mock LLM client。"""
    client = MagicMock()
    response = MagicMock()
    response.content = response_content
    client.chat = AsyncMock(return_value=response)
    return client


# ── compact_messages_with_prefix ─────────────────────────────────────────────


@pytest.mark.asyncio()
async def test_compact_messages_with_prefix_sends_original_messages_as_prefix():
    """LLM 收到的消息应包含原始对话前缀 + 末尾的压缩指令。"""
    messages = _paired_messages(10)
    client = _make_llm_client("压缩后的摘要")

    result, removed = await compact_messages_with_prefix(
        messages, client, keep_recent=4
    )

    # 应该删除了前 6 条（10 - 4 = 6）
    assert removed == 6
    # 第一条是续接摘要
    assert result[0]["role"] == "assistant"
    assert "压缩后的摘要" in result[0]["content"]
    # 保留的 4 条消息原样
    assert len(result) == 5  # 1 摘要 + 4 保留
    # LLM client.chat 至少被调用一次（P1-A 起审计可能追加纠错调用）
    client.chat.assert_awaited()
    # 发给 LLM 的第一条消息包含原始消息前缀 + 指令
    sent_messages = client.chat.call_args_list[0][0][0]
    # 前 6 条是原始 to_summarize 消息
    assert len(sent_messages) == 7  # 6 to_summarize + 1 instruction
    assert sent_messages[-1]["role"] == "user"
    assert sent_messages[-1]["content"] == COMPACTION_INSTRUCTION_ZH


@pytest.mark.asyncio()
async def test_compact_messages_with_prefix_empty_digest_raises():
    """LLM 返回空摘要 → CompactionError。"""
    messages = _paired_messages(8)
    client = _make_llm_client("")  # 空摘要

    with pytest.raises(CompactionError, match="空摘要"):
        await compact_messages_with_prefix(messages, client, keep_recent=4)


@pytest.mark.asyncio()
async def test_compact_messages_with_prefix_llm_exception_wraps_as_compaction_error():
    """LLM 调用抛异常 → CompactionError（包装原异常）。"""
    messages = _paired_messages(8)
    client = MagicMock()
    client.chat = AsyncMock(side_effect=RuntimeError("network error"))

    with pytest.raises(CompactionError, match="network error"):
        await compact_messages_with_prefix(messages, client, keep_recent=4)


@pytest.mark.asyncio()
async def test_compact_messages_with_prefix_nothing_to_compact():
    """消息数 <= keep_recent → CompactionError。"""
    messages = _paired_messages(4)
    client = _make_llm_client()

    with pytest.raises(CompactionError, match="nothing to compact"):
        await compact_messages_with_prefix(messages, client, keep_recent=4)


# ── ContextPipeline 集成 ─────────────────────────────────────────────────────


@pytest.mark.asyncio()
async def test_pipeline_prepare_async_with_llm_client_uses_prefix_path():
    """传入 llm_client 时，Layer 3 走 compact_messages_with_prefix。"""
    messages = _paired_messages(20)
    client = _make_llm_client("pipeline 压缩摘要")

    pipeline = ContextPipeline(
        # budget_tokens=1, threshold_ratio=0.5 → pressure=60/1=60 > 0.5
        # → _should_stop() 返回 False → LLM 压缩层被触发
        context_window=32_000, budget_tokens=1, threshold_ratio=0.5
    )
    llm_chat = AsyncMock(return_value="fallback")  # 不应被调用

    result, report = await pipeline.prepare_async(
        messages, llm_chat=llm_chat, llm_client=client, preserve_structure=True
    )

    # client.chat 应该被调用（prefix 路径），llm_chat 不应被调用
    client.chat.assert_awaited()
    llm_chat.assert_not_awaited()
    # 摘要内容应出现在续接消息里
    assert any("pipeline 压缩摘要" in str(m.get("content", "")) for m in result)


@pytest.mark.asyncio()
async def test_pipeline_prepare_async_without_llm_client_uses_legacy_path():
    """不传 llm_client 时，Layer 3 仍走 compact_messages（旧路径）。"""
    messages = _paired_messages(20)
    llm_chat = AsyncMock(return_value="legacy 摘要")

    pipeline = ContextPipeline(
        # budget_tokens=1, threshold_ratio=0.5 → pressure=60/1=60 > 0.5
        # → _should_stop() 返回 False → LLM 压缩层被触发
        context_window=32_000, budget_tokens=1, threshold_ratio=0.5
    )

    result, report = await pipeline.prepare_async(
        messages, llm_chat=llm_chat, preserve_structure=True
    )

    # llm_chat 应该被调用（compact_messages 路径）
    llm_chat.assert_awaited()
    # 有 LLM 摘要的续接消息
    assert any("legacy 摘要" in str(m.get("content", "")) for m in result)
