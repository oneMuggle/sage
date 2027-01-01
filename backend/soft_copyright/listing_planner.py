# ruff: noqa: UP006, UP007, UP035, UP045
"""软著材料 —— 清单规划（listing_planner）。

把收集到的源码行按软著审查口径截取为「源程序文档」正文：
单侧容量 = 行/页 × 页/侧（默认 50 × 30 = 1500 行），总容量 = 2 × 单侧
（默认 3000 行 = 前 30 页 + 后 30 页）。总行数不超过总容量时全量选用；
超过时取头部单侧容量行 + 尾部单侧容量行（默认 1500 + 1500，与参考
产物 2026-11-26 LLM_Multi 实测一致）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Sequence

DEFAULT_LINES_PER_PAGE = 50
DEFAULT_PAGES_PER_SIDE = 30


@dataclass
class ListingPlan:
    """一次清单规划的结果。"""

    lines: List[str] = field(default_factory=list)
    total_lines: int = 0
    selected_lines: int = 0
    head_lines: int = 0
    tail_lines: int = 0
    side_capacity: int = 0
    capacity: int = 0
    lines_per_page: int = DEFAULT_LINES_PER_PAGE
    pages_per_side: int = DEFAULT_PAGES_PER_SIDE
    estimated_pages: int = 0
    truncated: bool = False


def plan_listing(
    lines: Sequence[str],
    *,
    lines_per_page: int = DEFAULT_LINES_PER_PAGE,
    pages_per_side: int = DEFAULT_PAGES_PER_SIDE,
) -> ListingPlan:
    """按容量规则选出源程序文档正文的代码行。

    Raises:
        ValueError: ``lines_per_page`` 或 ``pages_per_side`` 小于 1。
    """
    if lines_per_page < 1:
        raise ValueError(f"lines_per_page 必须 >= 1，收到 {lines_per_page}")
    if pages_per_side < 1:
        raise ValueError(f"pages_per_side 必须 >= 1，收到 {pages_per_side}")

    side_capacity = lines_per_page * pages_per_side
    capacity = side_capacity * 2
    total = len(lines)
    if total <= capacity:
        selected = list(lines)
        head_lines = total
        tail_lines = 0
        truncated = False
    else:
        head_lines = side_capacity
        tail_lines = side_capacity
        selected = list(lines[:head_lines]) + list(lines[total - tail_lines :])
        truncated = True

    selected_count = len(selected)
    estimated_pages = (
        (selected_count + lines_per_page - 1) // lines_per_page if selected_count else 0
    )
    return ListingPlan(
        lines=selected,
        total_lines=total,
        selected_lines=selected_count,
        head_lines=head_lines,
        tail_lines=tail_lines,
        side_capacity=side_capacity,
        capacity=capacity,
        lines_per_page=lines_per_page,
        pages_per_side=pages_per_side,
        estimated_pages=estimated_pages,
        truncated=truncated,
    )


__all__ = [
    "DEFAULT_LINES_PER_PAGE",
    "DEFAULT_PAGES_PER_SIDE",
    "ListingPlan",
    "plan_listing",
]
