"""P2-G：cache-write（写入缓存）token 的提取、落库与计价。"""

from __future__ import annotations

import pytest

from backend.core.legacy.llm_client import extract_cache_write_tokens
from backend.services.usage_tracker import UsageTracker, estimate_cost_usd

pytestmark = pytest.mark.unit


# ==================== 提取 ====================


def test_extract_openai_prompt_details():
    usage = {"prompt_tokens_details": {"cache_write_tokens": 1234}}
    assert extract_cache_write_tokens(usage) == 1234


def test_extract_anthropic_creation_input_tokens():
    assert (
        extract_cache_write_tokens({"cache_creation_input_tokens": 567}) == 567
    )


def test_extract_top_level_write_tokens():
    assert extract_cache_write_tokens({"cache_write_tokens": 89}) == 89


def test_extract_cache_creation_split_5m_1h():
    usage = {
        "cache_creation": {
            "ephemeral_5m_input_tokens": 100,
            "ephemeral_1h_input_tokens": 50,
        }
    }
    assert extract_cache_write_tokens(usage) == 150


def test_extract_missing_or_invalid_returns_zero():
    assert extract_cache_write_tokens({}) == 0
    assert extract_cache_write_tokens(None) == 0
    assert (
        extract_cache_write_tokens({"cache_creation_input_tokens": "bad"}) == 0
    )


# ==================== 计价 ====================


def test_cost_write_premium_charged_above_input_rate():
    # claude-sonnet: $3/M input；400k 写 → 600k 未缓存输入 + 400k×1.25 写
    cost = estimate_cost_usd(
        "claude-sonnet",
        1_000_000,
        0,
        cached_tokens=0,
        cache_creation_tokens=400_000,
    )
    assert cost == pytest.approx(600_000 / 1e6 * 3.0 + 400_000 / 1e6 * 3.0 * 1.25)


def test_cost_without_write_is_unchanged():
    cost = estimate_cost_usd("claude-sonnet", 1_000_000, 0, cached_tokens=400_000)
    # 600k 全价 + 400k 缓存价（0.1×）
    assert cost == pytest.approx(600_000 / 1e6 * 3.0 + 400_000 / 1e6 * 3.0 * 0.1)


def test_cost_creation_clamped_into_prompt():
    # creation 折入 prompt 剩余区间，不重复计费
    cost = estimate_cost_usd(
        "claude-sonnet",
        1000,
        0,
        cached_tokens=800,
        cache_creation_tokens=800,
    )
    expected = 800 / 1e6 * 3.0 * 0.1 + 200 / 1e6 * 3.0 * 1.25
    assert cost == pytest.approx(expected)


def test_cost_unknown_model_returns_none():
    assert (
        estimate_cost_usd(
            "my-local-model", 1000, 0, cache_creation_tokens=10
        )
        is None
    )


# ==================== 记录链路 ====================


def test_record_uses_write_tokens_in_cost_and_totals():
    tracker = UsageTracker()

    entry = tracker.record(
        "claude-sonnet", 1_000_000, 0, cache_creation_tokens=400_000
    )

    assert entry.cache_creation_tokens == 400_000
    assert entry.estimated_cost_usd == pytest.approx(
        600_000 / 1e6 * 3.0 + 400_000 / 1e6 * 3.0 * 1.25
    )
    assert tracker.summary()["totals"]["cache_creation_tokens"] == 400_000


def test_record_write_zero_keeps_legacy_cost():
    tracker = UsageTracker()

    entry = tracker.record("claude-sonnet", 1_000_000, 0, cached_tokens=400_000)

    assert entry.estimated_cost_usd == pytest.approx(
        600_000 / 1e6 * 3.0 + 400_000 / 1e6 * 3.0 * 0.1
    )


def test_record_keeps_read_hits_when_write_tokens_present():
    """P2-G 回归：读命中与写缓存同响应时，读命中不得被兼容分支丢弃。

    多断点请求可同时 `cached_tokens`（读命中）>0 与 `cache_creation_tokens`
    （写入）>0——两者在 prompt 口径中互斥（命中部分 vs 新写部分）。
    """
    tracker = UsageTracker()

    entry = tracker.record(
        "claude-sonnet",
        1_000_000,
        0,
        cached_tokens=300_000,
        cache_creation_tokens=200_000,
    )

    assert entry.cache_read_tokens == 300_000
    assert entry.cache_creation_tokens == 200_000
    assert entry.estimated_cost_usd == pytest.approx(
        500_000 / 1e6 * 3.0
        + 300_000 / 1e6 * 3.0 * 0.1
        + 200_000 / 1e6 * 3.0 * 1.25
    )
