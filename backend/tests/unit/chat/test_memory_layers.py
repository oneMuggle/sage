"""P1-13: 记忆分层预算纯逻辑单测。"""

from __future__ import annotations

import pytest

from backend.chat.memory_layers import (
    LAYER_SHARES,
    TRUNCATION_MARKER,
    MemoryLayerBudget,
    fit_text_to_tokens,
    layer_token_budgets,
)
from backend.chat.token_estimator import estimate_tokens

pytestmark = pytest.mark.unit


class TestLayerBudgets:
    def test_budgets_sum_to_total(self):
        budgets = layer_token_budgets(1600)
        assert sum(budgets.values()) == 1600
        assert set(budgets) == set(LAYER_SHARES)
        # working 拿余数，占比最高
        assert budgets["working"] >= budgets["episodic"]

    def test_zero_total_yields_zero_budgets(self):
        assert all(value == 0 for value in layer_token_budgets(0).values())
        assert all(value == 0 for value in layer_token_budgets(-10).values())


class TestFitText:
    def test_under_budget_unchanged(self):
        text = "hello world"
        assert fit_text_to_tokens(text, 100) == text

    def test_empty_or_zero_budget(self):
        assert fit_text_to_tokens("", 100) == ""
        assert fit_text_to_tokens("abc", 0) == ""

    def test_over_budget_keeps_prefix_and_marker(self):
        text = "记" * 3000
        budget = 100
        fitted = fit_text_to_tokens(text, budget)
        assert fitted.startswith("记")
        assert fitted.endswith(TRUNCATION_MARKER.strip())
        assert len(fitted) < len(text)
        # 二分前缀 + 标记，预留 1 token 取整余量，保证不超过预算
        assert estimate_tokens(fitted) <= budget

    def test_tiny_budget_returns_empty_instead_of_bare_marker(self):
        """预算装不下标记时返回空串——绝不注入无正文的裸标记（评审 HIGH）。"""
        assert fit_text_to_tokens("记" * 100, 1) == ""
        assert fit_text_to_tokens("abc" * 100, 3) == ""


class TestMemoryLayerBudget:
    def test_fit_deducts_per_layer(self):
        plan = MemoryLayerBudget(1000)
        first = plan.fit("episodic", "记" * 2000)
        assert first
        assert plan.remaining("episodic") < plan.budgets["episodic"]
        # 层耗尽后返回空串，不影响其他层额度
        second = plan.fit("episodic", "记" * 2000)
        assert second == ""
        assert plan.exhausted("episodic")
        assert not plan.exhausted("semantic")
        assert plan.fit("semantic", "忆" * 200)

    def test_layers_are_independent(self):
        plan = MemoryLayerBudget(1000)
        plan.fit("working", "x" * 5000)
        # working 被耗尽，semantic 仍有自己的额度
        assert plan.exhausted("working")
        assert plan.remaining("semantic") > 0
        assert plan.fit("semantic", "y" * 100)

    def test_unknown_layer_gets_no_budget(self):
        plan = MemoryLayerBudget(1000)
        assert plan.fit("unknown", "text") == ""


class TestPackIndexed:
    """M1: 分层打包跳过超长条目继续填短条目（对标 hindsight fact_budget）。"""

    def test_skips_too_long_and_keeps_later_short_items(self):
        plan = MemoryLayerBudget(1000, active_layers={"episodic"})
        # episodic 独占 1000 token：超长项（~2000 token）+ 两个短项（各 ~5）
        long_text = "长" * 3000
        short_a = "短条目甲"
        short_b = "短条目乙"
        assert estimate_tokens(long_text) > plan.remaining("episodic")
        picked = plan.pack_indexed("episodic", [long_text, short_a, short_b])
        # 超长项被跳过自身，两条短项都被收下（旧 fit 会先截断吃掉全部预算）
        assert [i for i, _ in picked] == [1, 2]
        assert [t for _, t in picked] == [short_a, short_b]

    def test_fallback_truncates_first_when_nothing_fits(self):
        plan = MemoryLayerBudget(1000, active_layers={"episodic"})
        long_a = "长" * 3000
        long_b = "又" * 3000
        picked = plan.pack_indexed("episodic", [long_a, long_b])
        assert len(picked) == 1
        assert picked[0][0] == 0
        assert TRUNCATION_MARKER in picked[0][1]
        assert estimate_tokens(picked[0][1]) <= 1000

    def test_under_budget_keeps_all_in_order(self):
        plan = MemoryLayerBudget(1000, active_layers={"episodic"})
        texts = ["甲", "乙", "丙"]
        picked = plan.pack_indexed("episodic", texts)
        assert picked == [(0, "甲"), (1, "乙"), (2, "丙")]

    def test_empty_inputs_return_empty(self):
        plan = MemoryLayerBudget(1000, active_layers={"episodic"})
        assert plan.pack_indexed("episodic", ["", ""]) == []
        assert plan.pack_indexed("episodic", []) == []

    def test_deducts_used_budget(self):
        plan = MemoryLayerBudget(1000, active_layers={"episodic"})
        before = plan.remaining("episodic")
        plan.pack_indexed("episodic", ["甲" * 30, "乙" * 30])
        after = plan.remaining("episodic")
        assert after < before
        assert before - after == sum(
            estimate_tokens(t) for t in ["甲" * 30, "乙" * 30]
        )
