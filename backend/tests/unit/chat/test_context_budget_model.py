"""ContextBudget 单一预算模型（P1-5）：黄金值与边界。"""

from __future__ import annotations

from backend.chat.context_budget_model import (
    derive_run_budget,
    resolve_compact_threshold,
    resolve_context_budget,
    resolve_history_budget,
    resolve_inject_budget,
    resolve_memory_budget,
    resolve_retain_tokens,
    resolve_run_budget,
)


def test_run_budget_matches_legacy_formula():
    assert resolve_run_budget(128_000, 32_000) == (94_000, False)
    # 派生为 0 时回退默认 100k（legacy run_ctx_budget_tokens 语义）
    assert resolve_run_budget(8_192, 4_096) == (100_000, False)
    assert derive_run_budget(8_192, 4_096) == 0
    assert resolve_run_budget(None, None) == (100_000, False)


def test_run_budget_semantics_preserved(monkeypatch):
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", "0")
    assert resolve_run_budget(128_000, 32_000) == (0, True)
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", "900")
    assert resolve_run_budget(128_000, 32_000) == (900, False)
    assert resolve_run_budget(128_000, 32_000, overhead_tokens=5_000) == (1, False)


def test_history_budget_precedence(monkeypatch):
    monkeypatch.delenv("SAGE_HISTORY_TOKEN_BUDGET", raising=False)
    assert resolve_history_budget(128_000) == 128_000 - 16_384
    assert resolve_history_budget(None, explicit_compact_threshold=10_000) == 30_000
    assert resolve_history_budget(10_000, reserve_tokens=20_000) == 0
    monkeypatch.setenv("SAGE_HISTORY_TOKEN_BUDGET", "7777")
    assert resolve_history_budget(128_000) == 7_777


def test_compact_threshold_prefers_explicit():
    assert resolve_compact_threshold(6_000, 18_000) == 6_000
    assert resolve_compact_threshold(None, 18_000) == 18_000


def test_retain_tokens_formula(monkeypatch):
    monkeypatch.delenv("SAGE_COMPACT_KEEP_RECENT_TOKENS", raising=False)
    assert resolve_retain_tokens(100_000) == 20_000
    assert resolve_retain_tokens(10_000) == 2_000
    assert resolve_retain_tokens(100) == 33
    assert resolve_retain_tokens(None) == 12_000


def test_inject_and_memory_budgets():
    assert resolve_inject_budget(None) is None
    assert resolve_inject_budget(10_000) == 3_500
    assert resolve_inject_budget(5_000) == 3_000
    assert resolve_memory_budget(100_000, 10_000, 40_000) == 8_000
    assert resolve_memory_budget(10_000, 8_000, 3_000) == 500


def test_resolve_context_budget_composes():
    budget = resolve_context_budget(128_000, max_output_tokens=32_000)
    assert budget.run_budget_tokens == 94_000
    assert budget.history_budget_tokens == 128_000 - 16_384
    assert budget.compact_threshold_tokens == budget.history_budget_tokens
    assert budget.retain_tokens == 20_000
    assert budget.inject_budget_tokens == 44_800
