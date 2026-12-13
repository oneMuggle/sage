"""UsageAnchor：以 provider 实报 prompt_tokens 锚定完整请求 token 数。"""

from __future__ import annotations

from backend.chat.token_estimator import estimate_messages_tokens
from backend.chat.token_meter import UsageAnchor


def test_anchor_returns_provider_tokens_for_same_messages():
    msgs = [{"role": "user", "content": "hello"}]
    anchor = UsageAnchor()
    anchor.capture(msgs, {"prompt_tokens": 1200})
    assert anchor.total_request_tokens(msgs) == 1200


def test_anchor_counts_completion_and_new_user_turn():
    """P0: 预测下一次 prompt = prompt + completion + 新增轮次估算。

    completion 近似"本次响应将进入下一次 prompt 的 token"；delta 的首条
    assistant 正是该响应本身，已由 completion 计过，需跳过。
    """
    msgs = [{"role": "user", "content": "hello"}]
    anchor = UsageAnchor()
    anchor.capture(msgs, {"prompt_tokens": 1200, "completion_tokens": 30})
    extended = msgs + [
        {"role": "assistant", "content": "x" * 350},
        {"role": "user", "content": "next"},
    ]
    expected = 1200 + 30 + estimate_messages_tokens(extended[2:])
    assert anchor.total_request_tokens(extended) == expected


def test_anchor_skips_first_assistant_in_delta():
    msgs = [{"role": "user", "content": "hello"}]
    anchor = UsageAnchor()
    anchor.capture(msgs, {"prompt_tokens": 1200, "completion_tokens": 30})
    extended = msgs + [{"role": "assistant", "content": "x" * 350}]
    assert anchor.total_request_tokens(extended) == 1230


def test_anchor_rejects_changed_prefix_even_if_last_message_same():
    """P0: 前缀全量指纹——末条相同但前缀被改写时必须失效。"""
    prefix = [
        {"role": "user", "content": "a"},
        {"role": "assistant", "content": "b"},
    ]
    anchor = UsageAnchor()
    anchor.capture(prefix, {"prompt_tokens": 500})
    rewritten = [
        {"role": "user", "content": "CHANGED"},
        {"role": "assistant", "content": "b"},
    ]
    assert anchor.total_request_tokens(rewritten) is None


def test_anchor_rejects_model_key_mismatch():
    msgs = [{"role": "user", "content": "hello"}]
    anchor = UsageAnchor()
    anchor.capture(msgs, {"prompt_tokens": 1200}, model_key="openai:gpt-x")
    assert anchor.total_request_tokens(msgs, model_key="openai:gpt-y") is None
    assert anchor.total_request_tokens(msgs, model_key="openai:gpt-x") == 1200


def test_anchor_model_key_optional_for_query():
    msgs = [{"role": "user", "content": "hello"}]
    anchor = UsageAnchor()
    anchor.capture(msgs, {"prompt_tokens": 1200}, model_key="openai:gpt-x")
    assert anchor.total_request_tokens(msgs) == 1200


def test_anchor_returns_none_when_prefix_rewritten():
    msgs = [{"role": "user", "content": "hello"}]
    anchor = UsageAnchor()
    anchor.capture(msgs, {"prompt_tokens": 1200})
    rewritten = [{"role": "user", "content": "compacted summary"}]
    assert anchor.total_request_tokens(rewritten) is None


def test_anchor_ignores_invalid_usage():
    anchor = UsageAnchor()
    anchor.capture([{"role": "user", "content": "hi"}], {"prompt_tokens": 0})
    assert anchor.total_request_tokens([{"role": "user", "content": "hi"}]) is None
