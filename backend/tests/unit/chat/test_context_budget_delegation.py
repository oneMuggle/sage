"""既有预算入口与模型一致（P1-5 行为保持）。"""

from __future__ import annotations

from backend.chat.compaction_plan import resolve_keep_recent_tokens
from backend.chat.context_budget import budget_for_window
from backend.chat.history_context import history_token_budget
from backend.chat.memory_budget import compute_memory_budget
from backend.core.legacy.context_first_aid import (
    effective_budget_tokens,
    run_ctx_budget_tokens,
)


def test_run_budget_delegates(monkeypatch):
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    assert effective_budget_tokens(128_000, 32_000) == 94_000
    assert run_ctx_budget_tokens(128_000, 32_000) == 94_000
    assert run_ctx_budget_tokens(128_000, 32_000, overhead_tokens=5_000) == 89_000
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", "0")
    assert run_ctx_budget_tokens(128_000, 32_000) == 0


def test_history_budget_delegates(monkeypatch):
    monkeypatch.delenv("SAGE_HISTORY_TOKEN_BUDGET", raising=False)
    assert history_token_budget(128_000) == 128_000 - 16_384
    # 无窗口时回退 compact_threshold * 3（默认下限 18000）
    monkeypatch.delenv("SAGE_COMPACT_THRESHOLD", raising=False)
    assert history_token_budget(None) >= 18_000


def test_inject_and_retain_delegate():
    assert budget_for_window(10_000) == 3_500
    assert budget_for_window(None) is None
    assert resolve_keep_recent_tokens(100_000) == 20_000


def test_memory_budget_delegates():
    assert compute_memory_budget(100_000, 10_000, 40_000) == 8_000
    assert compute_memory_budget(10_000, 8_000, 3_000) == 500
