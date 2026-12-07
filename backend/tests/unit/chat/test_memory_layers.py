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
