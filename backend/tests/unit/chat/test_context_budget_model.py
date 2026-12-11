"""ContextBudget 单一预算模型（P1-5）：黄金值与边界。"""

from __future__ import annotations

from backend.chat.context_budget_model import (
    derive_compact_threshold,
    derive_run_budget,
    resolve_compact_threshold,
    resolve_context_budget,
    resolve_history_budget,
    resolve_inject_budget,
    resolve_memory_budget,
    resolve_output_reserve,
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


def test_derive_compact_threshold_follows_window(monkeypatch):
    """128K 窗口 − 4K 输出 − 13K 缓冲 − 31K 工具 = 79,904（≈窗口 62%）。"""
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    assert derive_compact_threshold(128_000, 4_096, 31_000) == 79_904
    # 无窗口 → 无法派生
    assert derive_compact_threshold(None) == 0
    # 小窗口派生 ≤ 0 → 0（不回退、不取负）
    assert derive_compact_threshold(8_192, 4_096) == 0
    # 工具开销吃掉全部余量 → 0
    assert derive_compact_threshold(20_000, 4_096, 99_000) == 0


def test_derive_compact_threshold_honors_run_env(monkeypatch):
    """显式 SAGE_RUN_CTX_BUDGET_TOKENS 与机械压缩线对齐；=0 退回窗口派生。"""
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", "50000")
    assert derive_compact_threshold(128_000, 4_096, 31_000) == 19_000
    # =0 表示机械压缩关闭，摘要线退回窗口派生（摘要成为唯一压缩层）
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", "0")
    assert derive_compact_threshold(128_000, 4_096, 31_000) == 79_904


def test_derive_compact_threshold_aligns_with_run_budget(monkeypatch):
    """窗口派生压缩线与 run_loop 机械压缩预算同源，永不漂移。"""
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    window, max_output, tools = 200_000, 8_192, 5_000
    run_budget, _disabled = resolve_run_budget(
        window, max_output, overhead_tokens=tools
    )
    assert derive_compact_threshold(window, max_output, tools) == run_budget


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


def test_derive_compact_threshold_caps_large_windows(monkeypatch):
    """512K/1M 窗口触发线不晚于窗口 90%；200K 及以下仍走绝对余量公式。"""
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    monkeypatch.delenv("SAGE_COMPACT_TRIGGER_RATIO", raising=False)
    assert derive_compact_threshold(524_288, 4_096) == 471_859
    assert derive_compact_threshold(1_048_576, 4_096) == 943_718
    assert derive_compact_threshold(1_048_576, 4_096, 17_000) == 926_718
    # 200K 窗口：绝对余量公式低于 90% 上限，行为与旧口径一致
    assert derive_compact_threshold(204_800, 8_192, 5_000) == 178_608


def test_compact_trigger_ratio_env_override(monkeypatch):
    """SAGE_COMPACT_TRIGGER_RATIO 可覆盖 90% 上限；非法值忽略。"""
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    monkeypatch.setenv("SAGE_COMPACT_TRIGGER_RATIO", "0.8")
    assert derive_compact_threshold(1_048_576, 4_096) == 838_860
    monkeypatch.setenv("SAGE_COMPACT_TRIGGER_RATIO", "1.5")
    assert derive_compact_threshold(1_048_576, 4_096) == 943_718
    monkeypatch.setenv("SAGE_COMPACT_TRIGGER_RATIO", "0")
    assert derive_compact_threshold(1_048_576, 4_096) == 943_718
    monkeypatch.setenv("SAGE_COMPACT_TRIGGER_RATIO", "-0.5")
    assert derive_compact_threshold(1_048_576, 4_096) == 943_718


def test_output_reserve_reserves_actual_for_big_output(monkeypatch):
    """max_tokens 超过 21K+13K 缓冲时按实际值预留，保证阈值 + max_tokens ≤ 窗口。"""
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    monkeypatch.delenv("SAGE_COMPACT_TRIGGER_RATIO", raising=False)
    assert resolve_output_reserve(32_000) == 21_000
    assert resolve_output_reserve(64_000) == 64_000
    assert resolve_output_reserve(64_000, 128_000) == 64_000
    assert resolve_output_reserve(999_999, 1_000_000) == 987_000
    assert derive_compact_threshold(1_048_576, 131_072) == 904_504
    # 128K 窗口 + 64K 输出：旧口径只预留 21K，不再安全，按实际预留
    assert derive_compact_threshold(128_000, 65_536) == 49_464
    # 200K 窗口 + 128K 输出：阈值 + max_tokens = 187K ≤ 200K，不再溢出
    assert derive_compact_threshold(200_000, 128_000) == 59_000


def test_retain_tokens_scale_large_windows(monkeypatch):
    """保留区上限随阈值温和放大：小窗口封顶 20K 不变。"""
    monkeypatch.delenv("SAGE_COMPACT_KEEP_RECENT_TOKENS", raising=False)
    assert resolve_retain_tokens(471_859) == 23_592
    assert resolve_retain_tokens(943_718) == 47_185
    assert resolve_retain_tokens(178_608) == 20_000
