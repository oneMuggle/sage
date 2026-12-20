# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容
"""P1-13: 记忆注入的分层 token 预算。

记忆总预算按层切分（profile/working/summary/episodic/semantic），渲染时
逐层扣减 —— 任何一层都不能吃掉其他层的额度。对标 minimax 的分层记忆
（hot MEMORY.md / summary index / tail / topic metadata / daily digest）。

本模块是零 I/O 的纯逻辑：预算切分、按预算截断文本、分层账本。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

from backend.chat.token_estimator import estimate_tokens

#: 各层预算占比（和必须为 1.0）。profile 同时覆盖用户画像 + 项目画像。
LAYER_SHARES: Dict[str, float] = {
    "profile": 0.20,
    "working": 0.35,
    "summary": 0.15,
    "episodic": 0.15,
    "semantic": 0.15,
}

#: 超出预算时的显式截断标记（自身计入预算）。
TRUNCATION_MARKER = "\n…[记忆已按预算截断]"


def layer_token_budgets(
    total_tokens: int,
    active_layers: Optional[Iterable[str]] = None,
) -> Dict[str, int]:
    """把记忆总预算按占比切到各层。

    ``active_layers`` 给定时：无内容的层额度为 0，有内容的层按原占比
    归一化分享全部预算（空层额度回收）。``None`` 保持 P1-13 旧口径
    （舍入余数并入 working）。
    """
    if total_tokens <= 0:
        return {layer: 0 for layer in LAYER_SHARES}
    if active_layers is None:
        budgets = {
            layer: int(total_tokens * share) for layer, share in LAYER_SHARES.items()
        }
        budgets["working"] += total_tokens - sum(budgets.values())
        return budgets

    active: Set[str] = {
        str(layer) for layer in active_layers if layer in LAYER_SHARES
    }
    if not active:
        return {layer: 0 for layer in LAYER_SHARES}
    share_sum = sum(LAYER_SHARES[layer] for layer in active)
    budgets = {
        layer: (
            int(total_tokens * LAYER_SHARES[layer] / share_sum)
            if layer in active
            else 0
        )
        for layer in LAYER_SHARES
    }
    remainder = total_tokens - sum(budgets.values())
    if remainder:
        # 余数给预算最大的活跃层（LAYER_SHARES 顺序下首个最大，确定性）
        target = max(
            (layer for layer in LAYER_SHARES if layer in active),
            key=lambda layer: budgets[layer],
        )
        budgets[target] += remainder
    return budgets


def fit_text_to_tokens(
    text: str,
    budget_tokens: int,
    *,
    marker: str = TRUNCATION_MARKER,
) -> str:
    """把文本压进 token 预算：预算内原样返回，超预算保留最长前缀 + 标记。

    二分查找最长前缀；预留标记自身成本并多留 1 token 取整余量，保证返回
    值估算不超过 ``budget_tokens``。预算 <= 0 或剩余额度装不下标记时返回
    空串（由调用方跳过该层，绝不注入无正文的裸标记）。
    """
    if not text or budget_tokens <= 0:
        return ""
    if estimate_tokens(text) <= budget_tokens:
        return text
    marker_cost = estimate_tokens(marker)
    avail = budget_tokens - marker_cost - 1
    if avail <= 0:
        return ""
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[:mid]) <= avail:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + marker


@dataclass
class MemoryLayerBudget:
    """分层预算账本：每层独立剩余额度，``fit`` 后扣减。

    ``active_layers`` 给定时启用空层额度回收（见 ``layer_token_budgets``）。
    """

    total_tokens: int
    active_layers: Optional[Set[str]] = None
    budgets: Dict[str, int] = field(init=False)
    used: Dict[str, int] = field(init=False)

    def __post_init__(self) -> None:
        self.budgets = layer_token_budgets(self.total_tokens, self.active_layers)
        self.used = {layer: 0 for layer in self.budgets}

    def remaining(self, layer: str) -> int:
        return max(0, self.budgets.get(layer, 0) - self.used.get(layer, 0))

    def exhausted(self, layer: str) -> bool:
        return self.remaining(layer) <= 0

    def fit(self, layer: str, text: str, *, marker: str = TRUNCATION_MARKER) -> str:
        """按该层剩余额度截断文本；返回空串表示该层已无额度。"""
        fitted = fit_text_to_tokens(text, self.remaining(layer), marker=marker)
        if fitted:
            self.used[layer] = self.used.get(layer, 0) + estimate_tokens(fitted)
        return fitted

    def pack_indexed(
        self,
        layer: str,
        texts: Iterable[str],
        *,
        marker: str = TRUNCATION_MARKER,
    ) -> List[Tuple[int, str]]:
        """按名次把多条文本填进该层预算（对标 hindsight select_facts_within_budget）。

        规则：
        1. 按输入顺序（名次）整条放得下才收——绝不为了塞进一条超长记忆而
           截断它；放不下的条目跳过自身，继续尝试后面的短条目；
        2. 一条都放不下但有非空文本时，保底把第一条非空文本按剩余额度
           截断收下（有命中就绝不返回空层）。

        Returns:
            ``[(原始下标, 已扣预算的文本), ...]``，保持输入顺序。
        """
        candidates = list(texts)
        picked: List[Tuple[int, str]] = []
        for idx, text in enumerate(candidates):
            if not text:
                continue
            cost = estimate_tokens(text)
            if cost <= self.remaining(layer):
                self.used[layer] = self.used.get(layer, 0) + cost
                picked.append((idx, text))
        if picked:
            return picked
        for idx, text in enumerate(candidates):
            if not text:
                continue
            fitted = self.fit(layer, text, marker=marker)
            if fitted:
                picked.append((idx, fitted))
            break
        return picked


__all__ = [
    "LAYER_SHARES",
    "TRUNCATION_MARKER",
    "MemoryLayerBudget",
    "fit_text_to_tokens",
    "layer_token_budgets",
]
