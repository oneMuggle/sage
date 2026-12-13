"""P1-A: 压缩熔断冷却阶梯（60→300→900s）+ 失败分类。"""

from __future__ import annotations

from backend.chat.compaction_breaker import (
    COOLDOWN_LADDER,
    CompactionCircuitBreaker,
    classify_failure,
)


def _open_once(breaker, now):
    for _ in range(breaker.MAX_FAILURES):
        breaker.record_failure(now=now)


def test_ladder_escalates_across_openings():
    assert COOLDOWN_LADDER[0] == 60.0
    breaker = CompactionCircuitBreaker()
    _open_once(breaker, 1000.0)
    assert breaker.is_open(now=1059.0)
    assert not breaker.is_open(now=1061.0)  # 半开（60s）
    _open_once(breaker, 2000.0)
    assert breaker.is_open(now=2299.0)
    assert not breaker.is_open(now=2301.0)  # 半开（300s）
    _open_once(breaker, 3000.0)
    assert breaker.is_open(now=3899.0)
    assert not breaker.is_open(now=3901.0)  # 半开（900s）


def test_success_resets_ladder():
    breaker = CompactionCircuitBreaker()
    _open_once(breaker, 1000.0)
    breaker.record_success()
    _open_once(breaker, 2000.0)
    # 成功后重新从第一档 60s 开始
    assert breaker.is_open(now=2059.0)
    assert not breaker.is_open(now=2061.0)


def test_explicit_cooldown_override_keeps_legacy_semantics():
    breaker = CompactionCircuitBreaker(cooldown_seconds=30.0)
    _open_once(breaker, 1000.0)
    assert breaker.is_open(now=1029.0)
    assert not breaker.is_open(now=1031.0)


def test_failure_count_still_reported():
    breaker = CompactionCircuitBreaker()
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.failure_count == 2


def test_classify_timeout():
    assert classify_failure(TimeoutError("timed out")) == "timeout"
    assert classify_failure(RuntimeError("request timeout")) == "timeout"


def test_classify_rate_limit():
    assert classify_failure(RuntimeError("429 Too Many Requests")) == "rate_limit"
    assert classify_failure(RuntimeError("provider overloaded")) == "rate_limit"


def test_classify_terminal():
    assert classify_failure(RuntimeError("401 Unauthorized")) == "terminal"
    assert classify_failure(RuntimeError("insufficient quota")) == "terminal"


def test_classify_other():
    assert classify_failure(RuntimeError("boom")) == "other"
