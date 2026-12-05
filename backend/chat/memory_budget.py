"""动态记忆预算 (M5，上下文管理优化方案)。

当前问题
--------
``backend/memory/manager.py`` 的 ``get_context`` 硬编码每类 3 条记忆、
100 字符截断，不随模型窗口调整。小窗口模型浪费空间，大窗口模型饥饿。

方案
----
根据上下文窗口大小动态计算记忆注入预算：

- system prompt: 固定（必须）
- history: 优先保障（至少 50% 剩余窗口）
- memory: 剩余空间的 60%（留 40% 给输出）

对标
----
- ``deepseek-harness`` 的 token budget 分配策略
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, List, Sequence, Tuple

from backend.chat.context_budget_model import (
    MAX_MEMORY_BUDGET_TOKENS,
    MIN_MEMORY_BUDGET_TOKENS,
    resolve_memory_budget,
)
from backend.chat.token_estimator import estimate_tokens

logger = logging.getLogger(__name__)

MEMORY_MIN_RATIO = 0.1
MAX_MEMORY_PREVIEW_CHARS = 800

# 记忆预算公式/常量统一由 ``backend.chat.context_budget_model`` 提供（P1-5）；
# 上方 re-export 保持既有导入路径不变。


@dataclass
class MemoryBudget:
    """记忆预算计算结果。"""

    total_budget: int
    per_category_budget: int
    max_items: int


def compute_memory_budget(
    context_window: int,
    system_prompt_tokens: int,
    history_tokens: int,
) -> int:
    """动态计算记忆注入预算。

    分配策略：
    - 剩余 = context_window - system_prompt - history
    - memory_budget = remaining * MEMORY_MAX_RATIO * (1 - OUTPUT_RESERVE_RATIO)
    - 夹在 [MIN_MEMORY_BUDGET_TOKENS, MAX_MEMORY_BUDGET_TOKENS] 之间
    """
    return resolve_memory_budget(
        context_window, system_prompt_tokens, history_tokens
    )


def memory_items_for_budget(
    budget_tokens: int,
    categories: int = 3,
    avg_item_tokens: int = 200,
) -> Tuple[int, int]:
    """把记忆 token 预算换算为 ``(每类条数上限, 总条数上限)``。

    P2：manager 直接按调用方给出的预算（``resolve_memory_budget`` 的结果）
    分配条目数，不再用"预算+16k 当窗口"的二次换算（会系统性放大 36%）。
    """
    if budget_tokens <= 0:
        return 1, 1
    max_items = max(1, int(budget_tokens) // max(1, int(avg_item_tokens)))
    per_category = max(1, max_items // max(1, int(categories)))
    return per_category, max_items


def compute_memory_budget_detail(
    context_window: int,
    system_prompt_tokens: int,
    history_tokens: int,
    categories: int = 3,
) -> MemoryBudget:
    """计算记忆预算的详细信息（含每类预算和最大条数）。"""
    total = compute_memory_budget(
        context_window, system_prompt_tokens, history_tokens
    )
    per_category = total // max(1, categories)
    avg_item_tokens = 200
    max_items = max(1, total // avg_item_tokens)
    return MemoryBudget(
        total_budget=total,
        per_category_budget=per_category,
        max_items=max_items,
    )


@dataclass
class MemoryItem:
    """记忆条目（轻量接口，兼容 MemoryManager 的输出）。"""

    content: str
    importance: float = 0.5
    category: str = "unknown"


def allocate_memory_items(
    budget_tokens: int,
    candidates: Sequence[MemoryItem],
    *,
    max_preview_chars: int = MAX_MEMORY_PREVIEW_CHARS,
) -> List[MemoryItem]:
    """在预算内按 importance 排序填充记忆条目。

    按 importance 降序排列，贪心填充直到超预算。
    单条内容截断到 max_preview_chars 字符。
    """
    if budget_tokens <= 0 or not candidates:
        return []

    sorted_candidates = sorted(
        candidates, key=lambda m: m.importance, reverse=True
    )

    result: List[MemoryItem] = []
    used = 0

    for item in sorted_candidates:
        preview = item.content[:max_preview_chars]
        item_tokens = estimate_tokens(preview)
        if used + item_tokens > budget_tokens:
            break
        result.append(item)
        used += item_tokens

    logger.info(
        "memory allocation: %d items, %d tokens used / %d budget",
        len(result), used, budget_tokens,
    )
    return result


def extract_memory_items(
    raw_memories: Sequence[Any],
    *,
    content_attr: str = "content",
    importance_attr: str = "importance",
    category_attr: str = "category",
) -> List[MemoryItem]:
    """从原始记忆对象提取 MemoryItem 列表。"""
    items: List[MemoryItem] = []
    for mem in raw_memories:
        if isinstance(mem, dict):
            content = str(mem.get(content_attr) or "")
            importance = float(mem.get(importance_attr) or 0.5)
            category = str(mem.get(category_attr) or "unknown")
        else:
            content = str(getattr(mem, content_attr, "") or "")
            importance = float(getattr(mem, importance_attr, 0.5) or 0.5)
            category = str(getattr(mem, category_attr, "unknown") or "unknown")
        if content.strip():
            items.append(
                MemoryItem(content=content, importance=importance, category=category)
            )
    return items


__all__ = [
    "MAX_MEMORY_BUDGET_TOKENS",
    "MAX_MEMORY_PREVIEW_CHARS",
    "MIN_MEMORY_BUDGET_TOKENS",
    "MemoryBudget",
    "MemoryItem",
    "allocate_memory_items",
    "compute_memory_budget",
    "compute_memory_budget_detail",
    "extract_memory_items",
    "memory_items_for_budget",
]
