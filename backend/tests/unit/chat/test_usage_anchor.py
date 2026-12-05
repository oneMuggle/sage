"""UsageAnchor：以 provider 实报 prompt_tokens 锚定完整请求 token 数。"""

from __future__ import annotations

from backend.chat.token_estimator import estimate_messages_tokens
from backend.chat.token_meter import UsageAnchor


def test_anchor_returns_provider_tokens_for_same_messages():
    msgs = [{"role": "user", "content": "hello"}]
    anchor = UsageAnchor()
    anchor.capture(msgs, {"prompt_tokens": 1200})
    assert anchor.total_request_tokens(msgs) == 1200


def test_anchor_adds_tail_estimate():
    msgs = [{"role": "user", "content": "hello"}]
    anchor = UsageAnchor()
    anchor.capture(msgs, {"prompt_tokens": 1200})
    extended = msgs + [{"role": "assistant", "content": "x" * 350}]
    expected = 1200 + estimate_messages_tokens(extended[1:])
    assert anchor.total_request_tokens(extended) == expected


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
