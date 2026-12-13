"""P2-B: 证据化缓存时钟（proven / cold / assumed / unknown）。"""

from __future__ import annotations

from backend.chat.cache_clock import CacheClock


def test_unknown_when_never_observed():
    clock = CacheClock(ttl_seconds=300)
    window = clock.cache_window(now_monotonic=1000.0)
    assert window.warm is False
    assert window.confidence == "unknown"
    assert window.last_touch is None


def test_assumed_warm_without_hit_evidence():
    clock = CacheClock(ttl_seconds=300)
    clock.observe(
        {"prompt_tokens": 2000, "cached_tokens": 0}, now_monotonic=1000.0
    )
    window = clock.cache_window(1000.0)
    assert window.warm is True
    assert window.confidence == "assumed"
    # TTL 过期 → 冷
    assert clock.cache_window(1400.0).warm is False


def test_proven_warm_and_expiry():
    clock = CacheClock(ttl_seconds=300)
    clock.observe(
        {"prompt_tokens": 2000, "cached_tokens": 1500}, now_monotonic=1000.0
    )
    window = clock.cache_window(1200.0)
    assert window.warm is True
    assert window.confidence == "proven"
    assert window.guaranteed_until == 1300.0
    assert clock.cache_window(1301.0).warm is False


def test_cold_after_break():
    clock = CacheClock(ttl_seconds=300)
    clock.observe(
        {"prompt_tokens": 2000, "cached_tokens": 1500}, now_monotonic=1000.0
    )
    clock.observe({"prompt_tokens": 2000, "cached_tokens": 0}, now_monotonic=1100.0)
    window = clock.cache_window(1100.0)
    assert window.warm is False
    assert window.confidence == "cold"


def test_usage_field_variants_are_normalized():
    clock = CacheClock(ttl_seconds=300)
    clock.observe({"cache_read_input_tokens": 800}, now_monotonic=10.0)
    assert clock.cache_window(10.0).confidence == "proven"

    clock.reset()
    clock.observe(
        {"prompt_tokens_details": {"cached_tokens": 900}}, now_monotonic=10.0
    )
    assert clock.cache_window(10.0).confidence == "proven"

    clock.reset()
    clock.observe({"cache_read": 700}, now_monotonic=10.0)
    assert clock.cache_window(10.0).confidence == "proven"


def test_observe_ignores_non_dict_usage():
    clock = CacheClock(ttl_seconds=300)
    clock.observe(None, now_monotonic=10.0)
    assert clock.cache_window(10.0).confidence == "unknown"


# ── P2-G：路由键（endpoint/model 切换即重置证据） ──────────────────────────


def test_route_key_change_resets_evidence():
    clock = CacheClock(ttl_seconds=300)
    clock.observe(
        {"cached_tokens": 1500}, now_monotonic=1000.0, route_key="ep1|model"
    )
    assert clock.cache_window(1000.0).confidence == "proven"

    # 新路由首个观测（0 命中）→ assumed（旧路由证据已清空；
    # 若未按路由重置，这里会是 cold）
    clock.observe(
        {"cached_tokens": 0}, now_monotonic=1010.0, route_key="ep2|model"
    )
    assert clock.cache_window(1010.0).confidence == "assumed"


def test_same_route_key_keeps_evidence():
    clock = CacheClock(ttl_seconds=300)
    clock.observe(
        {"cached_tokens": 1500}, now_monotonic=1000.0, route_key="ep1|model"
    )
    clock.observe(
        {"cached_tokens": 0}, now_monotonic=1010.0, route_key="ep1|model"
    )
    assert clock.cache_window(1010.0).confidence == "cold"


def test_route_key_none_keeps_legacy_behavior():
    clock = CacheClock(ttl_seconds=300)
    clock.observe({"cached_tokens": 1500}, now_monotonic=1000.0)
    clock.observe({"cached_tokens": 0}, now_monotonic=1010.0)
    assert clock.cache_window(1010.0).confidence == "cold"
