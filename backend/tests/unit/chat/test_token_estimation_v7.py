"""v7 P0-3：Token 估算补全（媒体块 + 工具 schema）单元测试。"""

from __future__ import annotations

import pytest

from backend.chat.token_estimator import (
    MEDIA_PART_TOKENS,
    estimate_agent_tools_tokens,
    estimate_messages_tokens,
    estimate_tools_tokens,
)

pytestmark = pytest.mark.unit


def _msg_with_image():
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": "看看这张图"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ],
    }


def test_image_block_adds_fixed_tokens():
    text_only = {"role": "user", "content": [{"type": "text", "text": "看看这张图"}]}
    with_image = _msg_with_image()
    delta = estimate_messages_tokens([with_image]) - estimate_messages_tokens(
        [text_only]
    )
    assert delta >= MEDIA_PART_TOKENS


def test_anthropic_style_image_block_counted():
    msg = {
        "role": "user",
        "content": [
            {"type": "text", "text": "分析"},
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": "AA"},
            },
        ],
    }
    text_only = {"role": "user", "content": [{"type": "text", "text": "分析"}]}
    assert estimate_messages_tokens([msg]) - estimate_messages_tokens(
        [text_only]
    ) >= MEDIA_PART_TOKENS


def test_string_content_unchanged():
    assert estimate_messages_tokens([{"role": "user", "content": "hello"}]) > 0


def test_tools_tokens_scales_with_schema_size():
    small = [
        {
            "type": "function",
            "function": {"name": "a", "parameters": {"type": "object"}},
        }
    ]
    big = [
        {
            "type": "function",
            "function": {
                "name": "a",
                "description": "x" * 2000,
                "parameters": {
                    "type": "object",
                    "properties": {"p": {"type": "string"}},
                },
            },
        }
    ]
    assert estimate_tools_tokens(small) > 0
    assert estimate_tools_tokens(big) > estimate_tools_tokens(small)


def test_tools_tokens_empty_is_zero():
    assert estimate_tools_tokens(None) == 0
    assert estimate_tools_tokens([]) == 0


def test_agent_tools_tokens_counts_available_tools():
    """正常路径与直接估算 get_available_tools() 结果同值。"""

    class _Agent:
        def get_available_tools(self):
            return [{"name": "bash", "description": "shell", "parameters": {}}]

    agent = _Agent()
    assert estimate_agent_tools_tokens(agent) == estimate_tools_tokens(
        agent.get_available_tools()
    )


def test_agent_tools_tokens_failure_degrades_to_zero():
    """工具枚举异常（如 MCP 注册表不可用）→ 0，不阻塞聊天主链。"""

    class _BrokenAgent:
        def get_available_tools(self):
            raise RuntimeError("MCP registry unavailable")

    assert estimate_agent_tools_tokens(_BrokenAgent()) == 0


def test_run_ctx_budget_subtracts_overhead(monkeypatch):
    from backend.core.legacy import context_first_aid

    monkeypatch.setenv(context_first_aid.ENV_RUN_CTX_BUDGET, "100000")
    assert context_first_aid.run_ctx_budget_tokens(overhead_tokens=30000) == 70000
    assert context_first_aid.run_ctx_budget_tokens() == 100000


def test_run_ctx_budget_overhead_floor_keeps_enabled(monkeypatch):
    """schema 开销吃光预算 → floor 到 1（始终压缩），不得误判为关闭。"""
    from backend.core.legacy import context_first_aid

    monkeypatch.setenv(context_first_aid.ENV_RUN_CTX_BUDGET, "1000")
    assert context_first_aid.run_ctx_budget_tokens(overhead_tokens=5000) == 1


def test_run_ctx_budget_env_zero_still_disables_with_overhead(monkeypatch):
    """env=0 显式关闭的语义不受 overhead 影响。"""
    from backend.core.legacy import context_first_aid

    monkeypatch.setenv(context_first_aid.ENV_RUN_CTX_BUDGET, "0")
    assert context_first_aid.run_ctx_budget_tokens(overhead_tokens=5000) == 0
