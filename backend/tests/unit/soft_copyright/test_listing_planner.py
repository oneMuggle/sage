# ruff: noqa: UP006, UP007, UP035, UP045
"""listing_planner 单元测试：容量截取（头尾各半）/ 页数估算 / 非法参数。"""
from __future__ import annotations

import pytest

from backend.soft_copyright.listing_planner import (
    DEFAULT_LINES_PER_PAGE,
    DEFAULT_PAGES_PER_SIDE,
    plan_listing,
)


def test_default_capacity_constants() -> None:
    assert DEFAULT_LINES_PER_PAGE == 50
    assert DEFAULT_PAGES_PER_SIDE == 30


def test_under_capacity_takes_all_lines() -> None:
    lines = [f"line {i}" for i in range(100)]

    plan = plan_listing(lines)

    assert plan.lines == lines
    assert plan.total_lines == 100
    assert plan.selected_lines == 100
    assert plan.head_lines == 100
    assert plan.tail_lines == 0
    assert plan.capacity == 3000
    assert plan.side_capacity == 1500
    assert plan.truncated is False
    assert plan.estimated_pages == 2


def test_exact_capacity_is_not_truncated() -> None:
    lines = [f"line {i}" for i in range(3000)]

    plan = plan_listing(lines)

    assert plan.selected_lines == 3000
    assert plan.truncated is False
    assert plan.estimated_pages == 60


def test_over_capacity_takes_head_and_tail_halves() -> None:
    lines = [f"line {i}" for i in range(5000)]

    plan = plan_listing(lines)

    assert plan.truncated is True
    assert plan.head_lines == 1500
    assert plan.tail_lines == 1500
    assert plan.selected_lines == 3000
    assert plan.lines[0] == "line 0"
    assert plan.lines[1499] == "line 1499"
    # 尾部从 total - tail = 3500 开始
    assert plan.lines[1500] == "line 3500"
    assert plan.lines[-1] == "line 4999"
    assert plan.estimated_pages == 60


def test_custom_page_parameters() -> None:
    lines = [f"line {i}" for i in range(2500)]

    plan = plan_listing(lines, lines_per_page=40, pages_per_side=25)

    assert plan.side_capacity == 1000
    assert plan.capacity == 2000
    assert plan.truncated is True
    assert plan.head_lines == 1000
    assert plan.tail_lines == 1000
    assert plan.lines[0] == "line 0"
    assert plan.lines[1000] == "line 1500"
    assert plan.lines[-1] == "line 2499"
    assert plan.estimated_pages == 50


def test_empty_lines_gives_zero_pages() -> None:
    plan = plan_listing([])

    assert plan.lines == []
    assert plan.selected_lines == 0
    assert plan.estimated_pages == 0
    assert plan.truncated is False


def test_partial_page_rounds_up() -> None:
    plan = plan_listing(["a"] * 51)

    assert plan.estimated_pages == 2


@pytest.mark.parametrize("bad", [0, -1])
def test_invalid_lines_per_page_raises(bad: int) -> None:
    with pytest.raises(ValueError, match="lines_per_page"):
        plan_listing(["a"], lines_per_page=bad)


@pytest.mark.parametrize("bad", [0, -5])
def test_invalid_pages_per_side_raises(bad: int) -> None:
    with pytest.raises(ValueError, match="pages_per_side"):
        plan_listing(["a"], pages_per_side=bad)
