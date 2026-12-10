"""上下文预算单一模型（P1-5）。

此前六套口径各自硬编码公式与阈值：
- run_loop 高水位：``window - min(max_output, 21k) - 13k``
- 历史截断：``window - reserve``（缺窗口时 ``compact_threshold * 3``，下限 18k）
- 压缩阈值：显式 env/settings > 窗口派生 > 历史预算（无窗口）
- 保留预算：``min(阈值/5, 20k)``，且不超过阈值 1/3
- 注入预算：``max(3k, window * 0.35)``
- 记忆预算：剩余空间的 60% × 60%，夹在 [500, 8000]

本模块是唯一事实源；各调用方保留原函数签名并薄委托，行为保持不变。
仅依赖 stdlib，避免任何 import 环。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

# ---- 常量 -----------------------------------------------------------------

DEFAULT_RUN_CTX_BUDGET_TOKENS = 100_000
ENV_RUN_CTX_BUDGET = "SAGE_RUN_CTX_BUDGET_TOKENS"
BUFFER_TOKENS = 13_000
MAX_OUTPUT_RESERVE = 21_000

HISTORY_RESERVE_TOKENS = 16_384
HISTORY_BUDGET_MULTIPLIER = 3
MIN_HISTORY_TOKEN_BUDGET = 18_000
ENV_HISTORY_BUDGET = "SAGE_HISTORY_TOKEN_BUDGET"

DEFAULT_COMPACT_THRESHOLD_TOKENS = 6_000

#: 触发线的窗口比例上限（2026-12-10 大窗口修正）：固定预留（21K 输出 +
#: 13K 缓冲）在 512K/1M 窗口中只占 3%~7%，纯绝对余量公式会把触发线推到
#: 90%+。上限保证触发线不晚于窗口的该比例；可用 env 覆盖（0<x<=1）。
MAX_COMPACT_TRIGGER_RATIO = 0.90
ENV_COMPACT_TRIGGER_RATIO = "SAGE_COMPACT_TRIGGER_RATIO"

#: 保留区上限的除数：retain_cap = max(MAX_KEEP_RECENT_TOKENS, 阈值 // 20)。
RETAIN_CAP_DIVISOR = 20

DEFAULT_KEEP_RECENT_TOKENS = 12_000
MIN_KEEP_RECENT_TOKENS = 2_000
MAX_KEEP_RECENT_TOKENS = 20_000
ENV_KEEP_RECENT_TOKENS = "SAGE_COMPACT_KEEP_RECENT_TOKENS"

INJECT_BUDGET_RATIO = 0.35
MIN_INJECT_BUDGET_TOKENS = 3_000

MEMORY_MAX_RATIO = 0.6
MEMORY_OUTPUT_RESERVE_RATIO = 0.4
MIN_MEMORY_BUDGET_TOKENS = 500
MAX_MEMORY_BUDGET_TOKENS = 8_000


@dataclass(frozen=True)
class ContextBudget:
    """一次上下文装配的预算快照（六套口径的唯一计算结果）。"""

    context_window: int
    max_output_tokens: int
    output_reserve: int
    tools_overhead_tokens: int
    history_reserve_tokens: int
    run_budget_tokens: int
    run_budget_disabled: bool
    history_budget_tokens: int
    compact_threshold_tokens: int
    retain_tokens: int
    inject_budget_tokens: Optional[int]


def _read_env_int(name: str) -> Optional[int]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        logger.warning("env %s=%r 不是合法整数，忽略", name, raw)
        return None


def _read_env_ratio(name: str, *, upper: float = 1.0) -> Optional[float]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        logger.warning("env %s=%r 不是合法小数，忽略", name, raw)
        return None
    if not 0.0 < value <= upper:
        logger.warning("env %s=%r 不在 (0, %.2f] 区间，忽略", name, raw, upper)
        return None
    return value


def resolve_trigger_ratio_cap() -> float:
    """触发线窗口比例上限：env SAGE_COMPACT_TRIGGER_RATIO > 默认 0.90。"""
    env_value = _read_env_ratio(ENV_COMPACT_TRIGGER_RATIO)
    return env_value if env_value is not None else MAX_COMPACT_TRIGGER_RATIO


def _apply_trigger_cap(base: int, context_window: int) -> int:
    """绝对余量公式结果与窗口比例上限取小（大窗口触发线不晚于窗口 90%）。"""
    if context_window <= 0:
        return base
    cap = int(context_window * resolve_trigger_ratio_cap())
    return min(base, cap)


def resolve_output_reserve(
    max_output_tokens: Optional[int],
    context_window: Optional[int] = None,
) -> int:
    """输出预留。

    旧口径 ``min(max_tokens, 21k)`` 与 13k 缓冲共同构成 34k 的输出安全余量；
    ``max_tokens`` 超过该组合余量（大窗口模型常见的 64K/128K 输出配置）时，
    按实际值预留、最多扣到 ``窗口 − 13k 缓冲``，保证
    ``阈值 + max_tokens ≤ 窗口``（不再固定封顶 21k，否则大输出配置必然溢出）。
    """
    max_out = max(0, int(max_output_tokens or 0))
    if max_out <= MAX_OUTPUT_RESERVE + BUFFER_TOKENS:
        return min(max_out, MAX_OUTPUT_RESERVE)
    if context_window is not None and context_window > 0:
        return min(max_out, max(0, int(context_window) - BUFFER_TOKENS))
    return max_out


def derive_run_budget(
    context_window: Optional[int],
    max_output_tokens: Optional[int],
) -> int:
    """窗口派生预算（未扣 overhead，未 floor）：0 表示无法派生。

    结果再与窗口比例上限取小（``MAX_COMPACT_TRIGGER_RATIO``），保证大窗口
    的机械压缩线不晚于窗口的 90%。
    """
    if not context_window or context_window <= 0:
        return 0
    window = int(context_window)
    raw = window - resolve_output_reserve(max_output_tokens, window) - BUFFER_TOKENS
    return max(0, _apply_trigger_cap(raw, window))


def derive_compact_threshold(
    context_window: Optional[int],
    max_output_tokens: Optional[int] = None,
    tools_tokens: int = 0,
) -> int:
    """窗口派生压缩阈值：run 预算 − 工具开销；0 表示无法派生。

    与 ``resolve_run_budget`` 同源：显式 ``SAGE_RUN_CTX_BUDGET_TOKENS`` > 0 时
    按该预算派生（括号内扣工具开销），保证「摘要压缩线」与「run_loop 机械压缩
    线」对齐；=0 表示机械压缩关闭，摘要线退回窗口派生。窗口未知且无 env 时
    返回 0，由调用方回退旧口径。
    """
    env_value = _read_env_int(ENV_RUN_CTX_BUDGET)
    if env_value is not None and env_value > 0:
        base = env_value
    else:
        base = derive_run_budget(context_window, max_output_tokens)
    if base <= 0:
        return 0
    return max(0, base - max(0, int(tools_tokens)))


def resolve_run_budget(
    context_window: Optional[int],
    max_output_tokens: Optional[int],
    overhead_tokens: int = 0,
    explicit_run: Optional[int] = None,
) -> Tuple[int, bool]:
    """返回 ``(budget, disabled)``。disabled=True 仅表示显式关闭（env=0）。"""
    if explicit_run is None:
        env_value = _read_env_int(ENV_RUN_CTX_BUDGET)
        if env_value is not None and env_value >= 0:
            explicit_run = env_value
    if explicit_run is not None:
        if explicit_run == 0:
            return 0, True
        return max(1, explicit_run - max(0, int(overhead_tokens))), False
    derived = derive_run_budget(context_window, max_output_tokens)
    base = derived if derived > 0 else DEFAULT_RUN_CTX_BUDGET_TOKENS
    return max(1, base - max(0, int(overhead_tokens))), False


def resolve_history_budget(
    context_window: Optional[int],
    reserve_tokens: int = HISTORY_RESERVE_TOKENS,
    explicit_history: Optional[int] = None,
    explicit_compact_threshold: Optional[int] = None,
) -> int:
    """历史截断预算：env > window-reserve > 阈值×3（下限 18k）。"""
    if explicit_history is None:
        env_value = _read_env_int(ENV_HISTORY_BUDGET)
        if env_value is not None and env_value > 0:
            explicit_history = env_value
    if explicit_history is not None and explicit_history > 0:
        return explicit_history
    if context_window is not None and context_window > 0:
        return max(0, int(context_window) - int(reserve_tokens))
    threshold = (
        explicit_compact_threshold
        if explicit_compact_threshold is not None
        else DEFAULT_COMPACT_THRESHOLD_TOKENS
    )
    return max(threshold * HISTORY_BUDGET_MULTIPLIER, MIN_HISTORY_TOKEN_BUDGET)


def resolve_compact_threshold(
    explicit_threshold: Optional[int], history_budget: int
) -> int:
    """压缩阈值：显式覆盖 > 历史预算（压缩先于截断触发）。"""
    if explicit_threshold is not None and explicit_threshold > 0:
        return explicit_threshold
    return history_budget


def resolve_retain_tokens(threshold: Optional[int]) -> int:
    """保留区 token 预算：env > 阈值/5（上限随阈值放大，小窗口封顶 20k）> 12k。

    上限 = ``max(20k, 阈值 // 20)``：128K/200K 窗口行为与旧口径一致（20k），
    512K/1M 窗口放大到 ≈24k/≈47k，避免大窗口压缩后保留区被 20k 硬截断。
    """
    env_value = _read_env_int(ENV_KEEP_RECENT_TOKENS)
    if env_value is not None and env_value > 0:
        return env_value
    if threshold and threshold > 0:
        retain_cap = max(MAX_KEEP_RECENT_TOKENS, threshold // RETAIN_CAP_DIVISOR)
        preferred = min(threshold // 5, retain_cap)
        floor = min(MIN_KEEP_RECENT_TOKENS, max(1, threshold // 3))
        return max(floor, preferred)
    return DEFAULT_KEEP_RECENT_TOKENS


def resolve_inject_budget(context_window: Optional[int]) -> Optional[int]:
    """注入块预算：max(3k, window × 0.35)；窗口未知返回 None。"""
    if not context_window or context_window <= 0:
        return None
    return max(MIN_INJECT_BUDGET_TOKENS, int(context_window * INJECT_BUDGET_RATIO))


def resolve_memory_budget(
    context_window: int,
    system_prompt_tokens: int,
    history_tokens: int,
) -> int:
    """记忆预算：剩余空间 × 0.6 × 0.6，夹在 [500, 8000]。"""
    if context_window <= 0:
        return MIN_MEMORY_BUDGET_TOKENS
    remaining = context_window - system_prompt_tokens - history_tokens
    if remaining <= 0:
        return MIN_MEMORY_BUDGET_TOKENS
    budget = int(remaining * MEMORY_MAX_RATIO * (1 - MEMORY_OUTPUT_RESERVE_RATIO))
    return max(MIN_MEMORY_BUDGET_TOKENS, min(budget, MAX_MEMORY_BUDGET_TOKENS))


def resolve_context_budget(
    context_window: Optional[int] = None,
    *,
    max_output_tokens: Optional[int] = None,
    tools_tokens: int = 0,
    reserve_tokens: int = HISTORY_RESERVE_TOKENS,
    explicit_history_budget: Optional[int] = None,
    explicit_compact_threshold: Optional[int] = None,
    explicit_run_budget: Optional[int] = None,
) -> ContextBudget:
    """一次解析六套预算，返回不可变快照。"""
    run_budget, disabled = resolve_run_budget(
        context_window,
        max_output_tokens,
        overhead_tokens=tools_tokens,
        explicit_run=explicit_run_budget,
    )
    history_budget = resolve_history_budget(
        context_window,
        reserve_tokens=reserve_tokens,
        explicit_history=explicit_history_budget,
        explicit_compact_threshold=explicit_compact_threshold,
    )
    compact_threshold = resolve_compact_threshold(
        explicit_compact_threshold, history_budget
    )
    return ContextBudget(
        context_window=int(context_window or 0),
        max_output_tokens=int(max_output_tokens or 0),
        output_reserve=resolve_output_reserve(max_output_tokens, context_window),
        tools_overhead_tokens=max(0, int(tools_tokens)),
        history_reserve_tokens=int(reserve_tokens),
        run_budget_tokens=run_budget,
        run_budget_disabled=disabled,
        history_budget_tokens=history_budget,
        compact_threshold_tokens=compact_threshold,
        retain_tokens=resolve_retain_tokens(compact_threshold),
        inject_budget_tokens=resolve_inject_budget(context_window),
    )


__all__ = [
    "BUFFER_TOKENS",
    "ContextBudget",
    "DEFAULT_COMPACT_THRESHOLD_TOKENS",
    "DEFAULT_KEEP_RECENT_TOKENS",
    "DEFAULT_RUN_CTX_BUDGET_TOKENS",
    "ENV_COMPACT_TRIGGER_RATIO",
    "ENV_HISTORY_BUDGET",
    "ENV_KEEP_RECENT_TOKENS",
    "ENV_RUN_CTX_BUDGET",
    "HISTORY_BUDGET_MULTIPLIER",
    "HISTORY_RESERVE_TOKENS",
    "INJECT_BUDGET_RATIO",
    "MAX_COMPACT_TRIGGER_RATIO",
    "MAX_KEEP_RECENT_TOKENS",
    "MAX_MEMORY_BUDGET_TOKENS",
    "MAX_OUTPUT_RESERVE",
    "MEMORY_MAX_RATIO",
    "MEMORY_OUTPUT_RESERVE_RATIO",
    "MIN_HISTORY_TOKEN_BUDGET",
    "MIN_INJECT_BUDGET_TOKENS",
    "MIN_KEEP_RECENT_TOKENS",
    "MIN_MEMORY_BUDGET_TOKENS",
    "RETAIN_CAP_DIVISOR",
    "derive_compact_threshold",
    "derive_run_budget",
    "resolve_compact_threshold",
    "resolve_context_budget",
    "resolve_history_budget",
    "resolve_inject_budget",
    "resolve_memory_budget",
    "resolve_output_reserve",
    "resolve_retain_tokens",
    "resolve_run_budget",
    "resolve_trigger_ratio_cap",
]
