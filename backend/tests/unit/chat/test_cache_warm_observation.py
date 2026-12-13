"""P2-E：cache warmer 观测（TTL 过期机会统计）测试。"""

from __future__ import annotations

import pytest

from backend.chat.cache_warm_observation import summarize_warm_opportunities
from backend.data.database import get_database
from backend.services.usage_tracker import UsageTracker
from backend.tests.conftest import ensure_session

pytestmark = pytest.mark.unit

TTL = 300
MARGIN = 120  # min(ttl, 120)


@pytest.fixture(autouse=True)
def _default_ttl(monkeypatch):
    monkeypatch.delenv("SAGE_PROMPT_CACHE_TTL_SECONDS", raising=False)


def _s(prompt=10000, cache=0, cached=0, ts=0, model="gpt-4o"):
    return {
        "model": model,
        "prompt_tokens": prompt,
        "cache_read_tokens": cache,
        "cached_tokens": cached,
        "created_at_ms": ts,
    }


# ==================== 纯函数口径 ====================


def test_empty_samples_returns_skeleton():
    obs = summarize_warm_opportunities([], [], TTL)

    assert obs["ttl_seconds"] == TTL
    assert obs["near_expiry_margin_seconds"] == MARGIN
    assert obs["samples"] == 0
    assert obs["ttl_expired_count"] == 0
    assert obs["missed_tokens"] == 0


def test_warm_kept_counts_nothing():
    samples = [
        _s(cache=9000, ts=0),
        _s(cache=8500, ts=400_000),
    ]

    obs = summarize_warm_opportunities(samples, [], TTL)

    assert obs["ttl_expired_count"] == 0
    assert obs["hit_evidence_samples"] == 2


def test_ttl_expired_beyond_near_window():
    samples = [
        _s(prompt=10000, cache=9000, ts=0),
        _s(prompt=10000, cache=0, ts=500_000),
    ]

    obs = summarize_warm_opportunities(samples, [], TTL)

    assert obs["ttl_expired_count"] == 1
    assert obs["near_expiry_count"] == 0
    assert obs["missed_tokens"] == 10000
    assert obs["missed_tokens_near_expiry"] == 0


def test_ttl_expired_near_boundary_inclusive():
    near = summarize_warm_opportunities(
        [_s(cache=9000, ts=0), _s(cache=0, ts=(TTL + MARGIN) * 1000)],
        [],
        TTL,
    )
    outside = summarize_warm_opportunities(
        [_s(cache=9000, ts=0), _s(cache=0, ts=(TTL + MARGIN) * 1000 + 1000)],
        [],
        TTL,
    )

    assert near["near_expiry_count"] == 1
    assert near["missed_tokens_near_expiry"] == 10000
    assert outside["ttl_expired_count"] == 1
    assert outside["near_expiry_count"] == 0


def test_gap_within_ttl_is_not_opportunity():
    samples = [_s(cache=9000, ts=0), _s(cache=0, ts=200_000)]

    obs = summarize_warm_opportunities(samples, [], TTL)

    assert obs["ttl_expired_count"] == 0


def test_prev_without_hit_evidence_is_ignored():
    samples = [_s(cache=0, ts=0), _s(cache=0, ts=500_000)]

    obs = summarize_warm_opportunities(samples, [], TTL)

    assert obs["ttl_expired_count"] == 0
    assert obs["hit_evidence_samples"] == 0


def test_compaction_between_pair_is_excluded():
    samples = [_s(cache=9000, ts=0), _s(cache=0, ts=500_000)]

    obs = summarize_warm_opportunities(samples, [200_000], TTL)

    assert obs["ttl_expired_count"] == 0


def test_model_change_is_excluded():
    samples = [
        _s(cache=9000, ts=0, model="gpt-4o"),
        _s(cache=0, ts=500_000, model="claude-sonnet-5"),
    ]

    obs = summarize_warm_opportunities(samples, [], TTL)

    assert obs["ttl_expired_count"] == 0


def test_history_rewrite_is_excluded():
    samples = [
        _s(prompt=10000, cache=9000, ts=0),
        _s(prompt=7000, cache=0, ts=500_000),
    ]

    obs = summarize_warm_opportunities(samples, [], TTL)

    assert obs["ttl_expired_count"] == 0


def test_small_prompt_is_excluded():
    samples = [
        _s(prompt=5000, cache=4500, ts=0),
        _s(prompt=1000, cache=0, ts=500_000),
    ]

    obs = summarize_warm_opportunities(samples, [], TTL)

    assert obs["ttl_expired_count"] == 0


def test_zero_or_negative_gap_is_skipped():
    samples = [
        _s(cache=9000, ts=5000),
        _s(cache=0, ts=5000),
        _s(cache=0, ts=4000),
    ]

    obs = summarize_warm_opportunities(samples, [], TTL)

    assert obs["ttl_expired_count"] == 0


def test_missed_tokens_uses_min_prompt_and_sums():
    samples = [
        _s(prompt=10000, cache=9000, ts=0),
        _s(prompt=12000, cache=0, ts=500_000),
        _s(prompt=9000, cache=8000, ts=1_000_000),
        _s(prompt=8000, cache=0, ts=1_500_000),
    ]

    obs = summarize_warm_opportunities(samples, [], TTL)

    assert obs["ttl_expired_count"] == 2
    assert obs["missed_tokens"] == 10000 + 8000


def test_max_samples_keeps_most_recent_rows():
    samples = [
        _s(cache=9000, ts=0),
        _s(cache=0, ts=500_000),
        _s(cache=0, ts=1_000_000),
        _s(cache=0, ts=1_500_000),
    ]

    obs = summarize_warm_opportunities(samples, [], TTL, max_samples=2)

    # 只评估最近两行（互为相邻对，且 prev 无命中证据）
    assert obs["samples"] == 2
    assert obs["ttl_expired_count"] == 0


def test_unsorted_samples_are_sorted_defensively():
    samples = [
        _s(cache=0, ts=500_000),
        _s(cache=9000, ts=0),
    ]

    obs = summarize_warm_opportunities(samples, [], TTL)

    assert obs["ttl_expired_count"] == 1


def test_custom_margin_zero_disables_near_count():
    samples = [_s(cache=9000, ts=0), _s(cache=0, ts=350_000)]

    obs = summarize_warm_opportunities(samples, [], TTL, margin_seconds=0)

    assert obs["ttl_expired_count"] == 1
    assert obs["near_expiry_count"] == 0


# ==================== DB 接线 ====================


def _seed(session_id, rows, endpoints=None):
    conn = get_database().get_connection()
    for index, (prompt, cache, ts) in enumerate(rows):
        endpoint = endpoints[index] if endpoints else None
        conn.execute(
            "INSERT INTO usage_events (id, session_id, model, prompt_tokens,"
            " completion_tokens, total_tokens, created_at, cached_tokens,"
            " cache_read_tokens, endpoint_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"warm-{session_id}-{index}",
                session_id,
                "gpt-4o",
                prompt,
                0,
                prompt,
                ts,
                cache,
                cache,
                endpoint,
            ),
        )
    conn.commit()


def test_tracker_observation_from_usage_events(setup_test_db):
    sid = "s-warm-db-1"
    ensure_session(setup_test_db, sid)
    _seed(sid, [(10000, 9000, 1000), (10000, 0, 401_000)])

    obs = UsageTracker().cache_warm_observation(sid)

    assert obs["ttl_seconds"] == TTL
    assert obs["samples"] == 2
    assert obs["hit_evidence_samples"] == 1
    assert obs["ttl_expired_count"] == 1
    assert obs["near_expiry_count"] == 1
    assert obs["missed_tokens"] == 10000


def test_session_summary_injects_observation(setup_test_db):
    sid = "s-warm-db-2"
    ensure_session(setup_test_db, sid)
    _seed(sid, [(10000, 9000, 1000), (10000, 0, 401_000)])

    summary = UsageTracker().session_summary(sid)

    assert "cache_warm_observation" in summary
    assert summary["cache_warm_observation"]["ttl_expired_count"] == 1


def test_observation_fails_open(monkeypatch):
    def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr("backend.data.database.get_database", _boom)

    obs = UsageTracker().cache_warm_observation("s-any")

    assert obs["ttl_expired_count"] == 0
    assert obs["ttl_seconds"] == TTL


def test_tracker_observation_skips_endpoint_change(setup_test_db):
    sid = "s-warm-db-3"
    ensure_session(setup_test_db, sid)
    _seed(
        sid,
        [(10000, 9000, 1000), (10000, 0, 401_000)],
        endpoints=["ep1", "ep2"],
    )

    obs = UsageTracker().cache_warm_observation(sid)

    assert obs["samples"] == 2
    assert obs["ttl_expired_count"] == 0
