"""Prompt cache 破坏归因（P2）：纯分类器黄金值。"""

from __future__ import annotations

from backend.chat.prompt_cache_attribution import CacheSample, attribute_cache_break


def _s(prompt=10_000, read=8_000, cached=0, at=1_000_000):
    return CacheSample(
        prompt_tokens=prompt,
        cache_read_tokens=read,
        cached_tokens=cached,
        created_at_ms=at,
    )


def test_warm_when_cache_read_kept():
    out = attribute_cache_break(_s(), _s(at=1_030_000))
    assert out["kind"] == "warm"


def test_compaction_reason_when_compaction_between():
    out = attribute_cache_break(
        _s(), _s(read=0, at=1_030_000), compaction_between=True
    )
    assert out["kind"] == "break"
    assert out["reason"] == "compaction"


def test_ttl_expired_reason_on_long_gap():
    out = attribute_cache_break(_s(), _s(read=0, at=1_400_000))
    assert out["reason"] == "ttl_expired"


def test_history_rewrite_reason_on_prompt_shrink():
    out = attribute_cache_break(_s(), _s(prompt=5_000, read=0, at=1_030_000))
    assert out["reason"] == "history_rewrite"


def test_small_prompt_not_judged():
    out = attribute_cache_break(_s(prompt=500, read=0), _s(prompt=500, read=0))
    assert out["kind"] == "small_prompt"


def test_unknown_reason_fallback():
    out = attribute_cache_break(_s(), _s(read=0, at=1_030_000))
    assert out["reason"] == "unknown"


def test_cached_tokens_fallback_field():
    # OpenAI 口径用 prompt_tokens_details.cached_tokens（cached_tokens 列）
    out = attribute_cache_break(_s(read=0, cached=8_000), _s(read=0, cached=7_000))
    assert out["kind"] == "warm"
