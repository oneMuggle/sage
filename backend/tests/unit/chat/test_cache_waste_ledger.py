"""P4-T2：会话级缓存浪费账本（pi cache-stats 移植）测试。"""

from __future__ import annotations

import pytest

from backend.chat.cache_waste_ledger import (
    NOISE_FLOOR_TOKENS,
    REASON_KEYS,
    load_session_cache_waste,
    summarize_cache_waste,
)
from backend.data.database import get_database
from backend.services.usage_tracker import UsageTracker
from backend.tests.conftest import ensure_session

pytestmark = pytest.mark.unit

TTL = 300


def _s(
    prompt=10000,
    cache=0,
    creation=0,
    cached=0,
    ts=0,
    model="gpt-4o",
    endpoint=None,
):
    return {
        "model": model,
        "endpoint_id": endpoint,
        "prompt_tokens": prompt,
        "cache_read_tokens": cache,
        "cache_creation_tokens": creation,
        "cached_tokens": cached,
        "created_at_ms": ts,
    }


# ==================== 纯函数口径 ====================


def test_empty_samples_returns_skeleton():
    out = summarize_cache_waste([], [], TTL)

    assert out["samples"] == 0
    assert out["miss_count"] == 0
    assert out["missed_tokens"] == 0
    assert out["missed_cost_usd"] == 0.0
    assert set(out["by_reason"]) == set(REASON_KEYS)
    assert all(v == {"count": 0, "missed_tokens": 0} for v in out["by_reason"].values())
    assert out["misses"] == []


def test_single_sample_counts_nothing():
    out = summarize_cache_waste([_s(cache=9000, ts=1000)], [], TTL)

    assert out["samples"] == 1
    assert out["miss_count"] == 0


def test_warm_pair_counts_nothing():
    out = summarize_cache_waste(
        [_s(cache=9000, ts=0), _s(cache=9200, ts=60_000)], [], TTL
    )

    assert out["miss_count"] == 0
    assert out["missed_tokens"] == 0


def test_full_miss_after_reported_cache_counted():
    out = summarize_cache_waste(
        [_s(prompt=10000, cache=9000, ts=0), _s(prompt=10000, cache=0, ts=60_000)],
        [],
        TTL,
    )

    assert out["miss_count"] == 1
    assert out["missed_tokens"] == 10000
    assert out["by_reason"]["unknown"]["count"] == 1
    assert out["by_reason"]["unknown"]["missed_tokens"] == 10000
    detail = out["misses"][0]
    assert detail["at_ms"] == 60_000
    assert detail["missed_tokens"] == 10000
    assert detail["idle_seconds"] == 60.0
    assert detail["reason"] == "unknown"
    assert detail["model_changed"] is False
    assert detail["endpoint_changed"] is False


def test_provider_without_cache_activity_never_counted():
    """从未报告过缓存活动的 provider（无 cache_read/cache_creation）不误报。"""
    out = summarize_cache_waste(
        [_s(prompt=10000, cache=0, ts=0), _s(prompt=10000, cache=0, ts=60_000)],
        [],
        TTL,
    )

    assert out["miss_count"] == 0


def test_miss_within_noise_floor_skipped():
    out = summarize_cache_waste(
        [_s(prompt=10000, cache=10000, ts=0), _s(prompt=10000, cache=9200, ts=60_000)],
        [],
        TTL,
    )

    assert out["miss_count"] == 0
    assert NOISE_FLOOR_TOKENS == 1024


def test_compaction_between_exempts_miss():
    out = summarize_cache_waste(
        [_s(prompt=10000, cache=9000, ts=0), _s(prompt=10000, cache=0, ts=60_000)],
        [30_000],
        TTL,
    )

    assert out["miss_count"] == 0


def test_model_change_counted_as_route_changed():
    out = summarize_cache_waste(
        [
            _s(prompt=10000, cache=9000, ts=0, model="gpt-4o"),
            _s(prompt=10000, cache=0, ts=60_000, model="deepseek-chat"),
        ],
        [],
        TTL,
    )

    assert out["miss_count"] == 1
    assert out["by_reason"]["route_changed"]["count"] == 1
    assert out["misses"][0]["reason"] == "route_changed"
    assert out["misses"][0]["model_changed"] is True
    assert out["misses"][0]["endpoint_changed"] is False


def test_endpoint_change_counted_as_route_changed():
    out = summarize_cache_waste(
        [
            _s(prompt=10000, cache=9000, ts=0, endpoint="ep1"),
            _s(prompt=10000, cache=0, ts=60_000, endpoint="ep2"),
        ],
        [],
        TTL,
    )

    assert out["miss_count"] == 1
    assert out["misses"][0]["reason"] == "route_changed"
    assert out["misses"][0]["endpoint_changed"] is True
    assert out["misses"][0]["model_changed"] is False


def test_ttl_expired_reason():
    out = summarize_cache_waste(
        [_s(prompt=10000, cache=9000, ts=0), _s(prompt=10000, cache=0, ts=401_000)],
        [],
        TTL,
    )

    assert out["miss_count"] == 1
    assert out["misses"][0]["reason"] == "ttl_expired"
    assert out["by_reason"]["ttl_expired"]["count"] == 1


def test_history_rewrite_reason():
    out = summarize_cache_waste(
        [_s(prompt=20000, cache=15000, ts=0), _s(prompt=15000, cache=0, ts=60_000)],
        [],
        TTL,
    )

    assert out["miss_count"] == 1
    assert out["misses"][0]["reason"] == "history_rewrite"
    assert out["missed_tokens"] == 15000


def test_missed_cost_uses_pricing_lookup():
    out = summarize_cache_waste(
        [_s(prompt=10000, cache=9000, ts=0), _s(prompt=10000, cache=0, ts=60_000)],
        [],
        TTL,
        pricing_lookup=lambda model: (10.0, 30.0),
    )

    # missed 10000 × 输入价 10/1M × (1 - 0.1 缓存折扣)
    assert out["missed_cost_usd"] == round(10000 * 10.0 * 0.9 / 1_000_000, 6)


def test_missed_cost_zero_when_lookup_unknown():
    out = summarize_cache_waste(
        [_s(prompt=10000, cache=9000, ts=0), _s(prompt=10000, cache=0, ts=60_000)],
        [],
        TTL,
        pricing_lookup=lambda model: None,
    )

    assert out["miss_count"] == 1
    assert out["missed_cost_usd"] == 0.0


def test_by_reason_self_consistent_and_details_capped():
    samples = [
        _s(prompt=10000, cache=9000, ts=0),
        _s(prompt=10000, cache=0, ts=30_000),  # unknown
        _s(prompt=10000, cache=9000, ts=60_000),
        _s(prompt=10000, cache=0, ts=500_000),  # ttl_expired
        _s(prompt=10000, cache=9000, ts=600_000),
        _s(prompt=10000, cache=0, ts=660_000),  # unknown
    ]
    out = summarize_cache_waste(samples, [], TTL, max_details=2)

    assert out["miss_count"] == 3
    assert sum(v["count"] for v in out["by_reason"].values()) == 3
    assert sum(v["missed_tokens"] for v in out["by_reason"].values()) == out["missed_tokens"]
    # 明细截断为最近 max_details 条
    assert len(out["misses"]) == 2
    assert [m["at_ms"] for m in out["misses"]] == [500_000, 660_000]


def test_max_samples_window_drops_old():
    samples = [
        _s(prompt=10000, cache=9000, ts=0),
        _s(prompt=10000, cache=0, ts=10_000),  # 窗口外（唯一 miss）
        _s(prompt=10000, cache=9000, ts=20_000),
        _s(prompt=10000, cache=9200, ts=30_000),  # warm（miss 在噪声地板内）
    ]
    out = summarize_cache_waste(samples, [], TTL, max_samples=2)

    assert out["samples"] == 2
    assert out["miss_count"] == 0


def test_legacy_cached_tokens_alias_opens_reported_gate():
    """review M1：legacy 行只有 cached_tokens（cache_read=0）也算报告过缓存。"""
    legacy = {
        "model": "gpt-4o",
        "endpoint_id": None,
        "prompt_tokens": 10000,
        "cache_read_tokens": 0,
        "cache_creation_tokens": 0,
        "cached_tokens": 9000,
        "created_at_ms": 0,
    }
    out = summarize_cache_waste([legacy, _s(prompt=10000, cache=0, ts=60_000)], [], TTL)

    assert out["miss_count"] == 1
    assert out["missed_tokens"] == 10000


def test_compaction_times_tolerate_non_numeric():
    """review L5：非数值 compaction 时间戳被跳过，不抛错且不影响合法值。"""
    out = summarize_cache_waste(
        [_s(prompt=10000, cache=9000, ts=0), _s(prompt=10000, cache=0, ts=60_000)],
        ["bad", None, 30_000],
        TTL,
    )

    assert out["miss_count"] == 0  # 30_000 仍然生效（compaction 豁免）


# ==================== DB 接线 ====================


def _seed(session_id, rows):
    """rows: [(prompt, cache_read, ts_ms, task_id|None)]"""
    conn = get_database().get_connection()
    for index, (prompt, cache, ts, task_id) in enumerate(rows):
        conn.execute(
            "INSERT INTO usage_events (id, session_id, model, prompt_tokens,"
            " completion_tokens, total_tokens, created_at, cached_tokens,"
            " cache_read_tokens, cache_creation_tokens, task_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"waste-{session_id}-{index}",
                session_id,
                "gpt-4o",
                prompt,
                0,
                prompt,
                ts,
                cache,
                cache,
                0,
                task_id,
            ),
        )
    conn.commit()


def test_load_session_cache_waste_reads_usage_events(setup_test_db):
    sid = "s-waste-db-1"
    ensure_session(setup_test_db, sid)
    _seed(
        sid,
        [
            (10000, 9000, 1000, None),
            (10000, 0, 61_000, None),
        ],
    )

    out = load_session_cache_waste(sid)

    assert out["samples"] == 2
    assert out["miss_count"] == 1
    assert out["missed_tokens"] == 10000
    # gpt-4o 定价已知（2.50/1M）→ 成本可估算
    assert out["missed_cost_usd"] == round(10000 * 2.5 * 0.9 / 1_000_000, 6)


def test_load_ignores_task_rows(setup_test_db):
    sid = "s-waste-db-2"
    ensure_session(setup_test_db, sid)
    _seed(
        sid,
        [
            (10000, 9000, 1000, None),
            # 子任务行（task_id 非空）插在中间：若被计入会放大 missed_tokens
            (50000, 0, 2000, "task-1"),
            (10000, 0, 61_000, None),
        ],
    )

    out = load_session_cache_waste(sid)

    assert out["samples"] == 2
    assert out["miss_count"] == 1
    assert out["missed_tokens"] == 10000


def test_session_summary_injects_cache_waste(setup_test_db):
    sid = "s-waste-db-3"
    ensure_session(setup_test_db, sid)
    _seed(sid, [(10000, 9000, 1000, None), (10000, 0, 61_000, None)])

    summary = UsageTracker().session_summary(sid)

    assert summary["cache_waste"]["miss_count"] == 1
    assert summary["cache_waste"]["missed_tokens"] == 10000


def test_load_fails_open(monkeypatch):
    def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr("backend.data.database.get_database", _boom)

    out = load_session_cache_waste("s-any")

    assert out["miss_count"] == 0
    assert out["samples"] == 0


def test_load_fails_open_on_summarize_error(monkeypatch, setup_test_db):
    """review M3：汇总/定价阶段异常同样 fail-open（不冒到 session_summary）。"""
    sid = "s-waste-db-4"
    ensure_session(setup_test_db, sid)
    _seed(sid, [(10000, 9000, 1000, None), (10000, 0, 61_000, None)])

    def _boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(
        "backend.chat.cache_waste_ledger.summarize_cache_waste", _boom
    )
    out = load_session_cache_waste(sid)

    assert out["miss_count"] == 0
    assert out["samples"] == 0


def test_load_limit_controls_window(setup_test_db):
    """review L1：limit 决定观测窗口（不被默认 max_samples=500 再截断）。"""
    sid = "s-waste-db-5"
    ensure_session(setup_test_db, sid)
    _seed(
        sid,
        [
            (10000, 9000, 1000, None),
            (10000, 0, 61_000, None),
            (10000, 9000, 121_000, None),
        ],
    )

    # 全量：A(9000)→B(0) 计 1 次 miss
    assert load_session_cache_waste(sid)["miss_count"] == 1
    # limit=2：只看最近两条（B→C，missed=1000 ≤ 噪声地板）→ 0
    out = load_session_cache_waste(sid, limit=2)
    assert out["samples"] == 2
    assert out["miss_count"] == 0
