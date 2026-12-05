"""切点规划（P1）：token 保留预算 + 最近 user/assistant 锚点。"""

from __future__ import annotations

from backend.chat.compaction_plan import plan_compaction_cut, resolve_keep_recent_tokens
from backend.chat.token_estimator import estimate_messages_tokens


def _conversation(rounds: int, size: int = 400):
    msgs = []
    for i in range(rounds):
        msgs.append({"role": "user", "content": f"u{i} " + "x" * size})
        msgs.append({"role": "assistant", "content": f"a{i} " + "y" * size})
    return msgs


def test_token_budget_keeps_recent_suffix():
    msgs = _conversation(10)
    cut = plan_compaction_cut(msgs, keep_recent=2, keep_recent_tokens=1200)
    kept_tokens = estimate_messages_tokens(msgs[cut:])
    assert kept_tokens <= 1600  # 单条消息粒度，允许一条溢出


def test_last_user_message_is_never_summarized():
    msgs = _conversation(10) + [{"role": "user", "content": "最新指令"}]
    cut = plan_compaction_cut(msgs, keep_recent=1, keep_recent_tokens=None)
    assert cut <= len(msgs) - 1
    assert any(m["content"] == "最新指令" for m in msgs[cut:])


def test_keep_recent_messages_floor_still_applies():
    msgs = _conversation(3)
    cut = plan_compaction_cut(msgs, keep_recent=4, keep_recent_tokens=10)
    assert len(msgs[cut:]) >= 4


def test_resolve_keep_recent_tokens_bounds():
    assert resolve_keep_recent_tokens(100_000) <= 20_000
    assert resolve_keep_recent_tokens(10_000) >= 2_000
    assert resolve_keep_recent_tokens(None) > 0


def test_small_threshold_does_not_swallow_whole_history():
    # 小阈值（测试/小窗口）下保留预算必须小于阈值，否则永远无可压缩前缀
    assert resolve_keep_recent_tokens(100) < 100
