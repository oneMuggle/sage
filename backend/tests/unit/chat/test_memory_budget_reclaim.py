"""P1: 分层预算空层额度回收。"""
from __future__ import annotations

from backend.chat.memory_layers import MemoryLayerBudget, layer_token_budgets


def test_inactive_layers_reclaim_zero_and_shares_sum_to_total() -> None:
    budgets = layer_token_budgets(
        1000, active_layers={"profile", "episodic", "semantic"}
    )
    assert budgets["working"] == 0
    assert budgets["summary"] == 0
    assert sum(budgets.values()) == 1000
    # episodic/semantic 原占比 0.15，profile 0.20 → 归一化后各 0.3
    assert budgets["episodic"] == 300
    assert budgets["semantic"] == 300
    assert budgets["profile"] == 400


def test_unknown_active_layers_are_ignored() -> None:
    budgets = layer_token_budgets(100, active_layers={"episodic", "nope"})
    assert budgets["episodic"] == 100
    assert budgets["profile"] == 0


def test_empty_active_set_yields_all_zero() -> None:
    budgets = layer_token_budgets(100, active_layers=set())
    assert set(budgets.values()) == {0}


def test_no_active_param_keeps_legacy_behaviour() -> None:
    budgets = layer_token_budgets(1000)
    assert budgets == {
        "profile": 200,
        "working": 350,
        "summary": 150,
        "episodic": 150,
        "semantic": 150,
    }


def test_budget_object_accepts_active_layers() -> None:
    plan = MemoryLayerBudget(1000, active_layers={"episodic"})
    assert plan.budgets["episodic"] == 1000
    assert plan.budgets["working"] == 0
