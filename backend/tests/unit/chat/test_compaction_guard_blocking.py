"""P0: rapid-refill 守卫从"只告警"升级为"可拦截 LLM 压缩"。

设计口径（对标 ZCode rapid-refill protection）：

- 距上次压缩不足冷却期（默认 30s）的压缩记为"快速回填"；
- 连续 3 次快速回填后，后续压缩不再调用 LLM，改走确定性 floor；
- 非快速压缩（间隔超过冷却期）把连续计数清零，允许恢复 LLM 摘要。
"""

from __future__ import annotations

from backend.chat.compaction_guard import (
    DEFAULT_MAX_CONSECUTIVE_RAPID_REFILLS,
    CompactionGuard,
)


def test_cooldown_blocks_llm_after_recent_compaction():
    guard = CompactionGuard(cooldown_seconds=30.0)
    guard.record(now=100.0)
    assert guard.llm_blocked_reason(now=110.0) == "cooldown"


def test_no_block_after_cooldown():
    guard = CompactionGuard(cooldown_seconds=30.0)
    guard.record(now=100.0)
    assert guard.llm_blocked_reason(now=140.0) is None


def test_rapid_counter_increments_on_consecutive_quick_compactions():
    guard = CompactionGuard(cooldown_seconds=30.0)
    guard.record(now=100.0)  # 首次：无前序，计数 0
    assert guard.consecutive_rapid_refills == 0
    guard.record(now=110.0)  # 快速 1
    guard.record(now=120.0)  # 快速 2
    assert guard.consecutive_rapid_refills == 2


def test_three_consecutive_rapid_refills_block():
    guard = CompactionGuard(cooldown_seconds=30.0)
    for t in (100.0, 110.0, 120.0, 130.0):
        guard.record(now=t)
    assert guard.consecutive_rapid_refills == DEFAULT_MAX_CONSECUTIVE_RAPID_REFILLS
    assert guard.llm_blocked_reason(now=135.0) == "rapid_refill"


def test_slow_compaction_resets_rapid_counter():
    guard = CompactionGuard(cooldown_seconds=30.0)
    guard.record(now=100.0)
    guard.record(now=110.0)
    guard.record(now=200.0)  # 间隔 90s → 非快速，清零
    assert guard.consecutive_rapid_refills == 0
    guard.record(now=210.0)
    assert guard.llm_blocked_reason(now=215.0) == "cooldown"


def test_rapid_block_only_while_refill_is_rapid():
    """连续计数未清零但本次间隔已够长时，不应再报 rapid_refill。"""
    guard = CompactionGuard(cooldown_seconds=30.0)
    for t in (100.0, 110.0, 120.0, 130.0):
        guard.record(now=t)
    # 300s 后再次触发：本次不再"快速"，允许 LLM，计数在 record 时清零
    assert guard.llm_blocked_reason(now=300.0) is None


def test_reset_clears_rapid_state():
    guard = CompactionGuard(cooldown_seconds=30.0)
    for t in (100.0, 110.0, 120.0, 130.0):
        guard.record(now=t)
    guard.reset()
    assert guard.consecutive_rapid_refills == 0
    assert guard.llm_blocked_reason(now=131.0) is None


def test_should_skip_semantics_unchanged_for_legacy_callers():
    """旧调用方（prepare_async 路径）的冷却语义保持不变。"""
    guard = CompactionGuard(cooldown_seconds=30.0)
    guard.record(now=100.0)
    assert guard.should_skip(now=110.0) is not None
    assert guard.should_skip(now=140.0) is None
