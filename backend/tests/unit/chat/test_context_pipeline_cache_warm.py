"""P2-A: 缓存温热门控 tail_demotion + TTL 解析。"""

from __future__ import annotations

from backend.chat.context_pipeline import ContextPipeline
from backend.chat.prompt_cache_attribution import (
    DEFAULT_TTL_SECONDS,
    resolve_cache_ttl_seconds,
)


# ── 门控判定 ─────────────────────────────────────────────────────────────────


def test_cold_cache_always_runs_tail_demotion():
    pipeline = ContextPipeline(context_window=8000)
    assert pipeline._should_run_tail_demotion(False, 6400)


def test_warm_cache_skips_tail_demotion_below_pressure_gate():
    pipeline = ContextPipeline(context_window=8000)
    assert not pipeline._should_run_tail_demotion(True, int(8000 * 0.7))


def test_warm_cache_runs_tail_demotion_at_high_pressure():
    pipeline = ContextPipeline(context_window=8000)
    assert pipeline._should_run_tail_demotion(True, int(8000 * 0.9))


def test_window_unknown_keeps_legacy_behavior():
    pipeline = ContextPipeline(context_window=0)
    assert pipeline._should_run_tail_demotion(True, 1000)


# ── 参数透传冒烟 ─────────────────────────────────────────────────────────────


def test_prepare_accepts_cache_warm_keyword():
    pipeline = ContextPipeline(context_window=8000)
    messages = [{"role": "user", "content": "hi"}]
    _, report = pipeline.prepare(messages, cache_warm=True, record_event=False)
    assert report.layers_applied == []


# ── TTL 解析 ─────────────────────────────────────────────────────────────────


def test_resolve_cache_ttl_default(monkeypatch):
    monkeypatch.delenv("SAGE_PROMPT_CACHE_TTL_SECONDS", raising=False)
    assert resolve_cache_ttl_seconds() == DEFAULT_TTL_SECONDS


def test_resolve_cache_ttl_env_override(monkeypatch):
    monkeypatch.setenv("SAGE_PROMPT_CACHE_TTL_SECONDS", "120")
    assert resolve_cache_ttl_seconds() == 120


def test_resolve_cache_ttl_invalid_falls_back(monkeypatch):
    monkeypatch.setenv("SAGE_PROMPT_CACHE_TTL_SECONDS", "bad")
    assert resolve_cache_ttl_seconds() == DEFAULT_TTL_SECONDS
    monkeypatch.setenv("SAGE_PROMPT_CACHE_TTL_SECONDS", "0")
    assert resolve_cache_ttl_seconds() == DEFAULT_TTL_SECONDS
