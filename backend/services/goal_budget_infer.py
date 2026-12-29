# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v57：从目标文本推断「显式声明」的预算上限（对标 minimax objective limits）。

只认**显式数值上限**（阿拉伯数字 + 明确量词/边界词）：

- 「最多 20 轮」/「20 轮以内」 → ``max_rounds``
- 「2 小时内」/「不超过 2 小时」 → ``max_hours``
- 「30 分钟内」 → ``max_hours``（/60）
- 「2 天内」 → ``max_hours``（×24，钳到 24）
- 「50 万 tokens」/「500000 tokens」 → ``max_tokens``

含糊措辞（尽快完成 / 别太贵 / 省着点）一律**不**推断；中文数字不识别。
调用方（``GoalService.create_goal``）只按「收紧」语义使用：推断值必须比
当前生效值更严格才覆盖 —— 不会放宽默认值，也不会覆盖用户显式放宽。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

MAX_ROUNDS_RANGE = (1, 1000)
MAX_HOURS_RANGE = (0.1, 24.0)
MAX_TOKENS_RANGE = (1000, 100_000_000)

# 边界词与数字之间允许少量非数字填充（如「最多消耗 50 万 tokens」）；
# 不超过 必须在 超过 之前（前者包含后者）。
_BOUNDARY = r"(?:最多|不超过|至多|超过)[^\d\n]{0,6}"
_ROUNDS_PATTERNS = (
    re.compile(_BOUNDARY + r"(\d{1,4})\s*轮"),
    re.compile(r"(\d{1,4})\s*轮(?:以内|之内|内)"),
)
_HOURS_PATTERNS = (
    re.compile(_BOUNDARY + r"(\d+(?:\.\d+)?)\s*(?:个)?小时"),
    re.compile(r"(\d+(?:\.\d+)?)\s*(?:个)?小时(?:以内|之内|内)"),
)
_MINUTES_PATTERNS = (
    re.compile(_BOUNDARY + r"(\d+(?:\.\d+)?)\s*分钟"),
    re.compile(r"(\d+(?:\.\d+)?)\s*分钟(?:以内|之内|内)"),
)
_DAYS_PATTERNS = (
    re.compile(_BOUNDARY + r"(\d+(?:\.\d+)?)\s*天"),
    re.compile(r"(\d+(?:\.\d+)?)\s*天(?:以内|之内|内)"),
)
_TOKENS_PATTERNS = (
    re.compile(
        _BOUNDARY + r"(\d+(?:\.\d+)?)\s*(万)?\s*(?:tokens?|令牌)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(\d+(?:\.\d+)?)\s*(万)?\s*(?:tokens?|令牌)\s*(?:以内|之内|内)",
        re.IGNORECASE,
    ),
)


def _first_float(patterns: Any, text: str) -> Optional[float]:
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            try:
                return float(match.group(1))
            except (TypeError, ValueError):
                return None
    return None


def _clamp(value: float, bounds: Any) -> float:
    low, high = bounds
    return max(low, min(high, value))


def infer_explicit_budget(text: str) -> Dict[str, Any]:
    """从文本中提取显式预算上限；无显式上限返回 ``{}``。"""
    inferred: Dict[str, Any] = {}
    if not text or not isinstance(text, str):
        return inferred

    rounds = _first_float(_ROUNDS_PATTERNS, text)
    if rounds is not None:
        low, high = MAX_ROUNDS_RANGE
        inferred["max_rounds"] = int(round(_clamp(rounds, (low, high))))

    hours_candidates: List[float] = []
    for patterns in (_HOURS_PATTERNS, _MINUTES_PATTERNS, _DAYS_PATTERNS):
        value = _first_float(patterns, text)
        if value is None:
            continue
        if patterns is _MINUTES_PATTERNS:
            hours_candidates.append(value / 60.0)
        elif patterns is _DAYS_PATTERNS:
            hours_candidates.append(value * 24.0)
        else:
            hours_candidates.append(value)
    if hours_candidates:
        low, high = MAX_HOURS_RANGE
        inferred["max_hours"] = _clamp(min(hours_candidates), (low, high))

    tokens_value: Optional[float] = None
    for pattern in _TOKENS_PATTERNS:
        match = pattern.search(text)
        if match:
            try:
                raw = float(match.group(1))
            except (TypeError, ValueError):
                continue
            if match.group(2):  # 万
                raw *= 10_000
            tokens_value = raw
            break
    if tokens_value is not None:
        low, high = MAX_TOKENS_RANGE
        inferred["max_tokens"] = int(_clamp(tokens_value, (low, high)))

    return inferred
