"""O(1) 表面 token 增量跟踪 (M4，上下文管理优化方案)。

参考 ``deepseek-harness`` 的 Shadow Price Protocol：避免每次请求前全量重算
surface tokens，而是在压缩事件时"声称"（claim）一个 token 数，后续替换时
消费该 claim，差值即增量。这是 O(1) 操作。

问题背景
--------
每次 LLM 请求前都需要估算当前上下文的 token 数（用于压力判断、预算分配）。
朴素实现是遍历所有消息重新计算——O(n) 操作，n 为消息数。对于长对话
（>100 条消息），这个开销不可忽视。

设计思路
--------
压缩发生时，记录被压缩内容的 token 数作为 claim；后续替换（摘要消息）
发生时，消费 claim，surface_tokens += new_tokens - claim.tokens。
无压缩事件时，claim 为 None，直接累加新消息 token。

对标文件
--------
- ``deepseek-harness/packages/compaction/token-meter/src/shadow-price.ts``
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class ShadowClaim:
    """压缩事件产生的 token 声称。

    压缩发生时记录：被压缩的消息范围 (start_seq, end_seq) 以及
    节省的 token 数（removed_tokens - summary_tokens）。

    后续替换（摘要消息）发生时，通过匹配 (start_seq, end_seq) 消费此 claim。
    """

    start_seq: int
    end_seq: int
    tokens: int


@dataclass
class SurfaceTracker:
    """O(1) 表面 token 增量跟踪。

    用法::

        tracker = SurfaceTracker()
        tracker.add(new_message_tokens)
        tracker.on_compaction(start_seq=0, end_seq=50, removed_tokens=10000, summary_tokens=500)
        tracker.on_replacement(start_seq=0, end_seq=50, new_tokens=500)
        print(tracker.surface_tokens)  # O(1)
    """

    surface_tokens: int = 0
    claim: Optional[ShadowClaim] = None

    def on_compaction(
        self,
        start_seq: int,
        end_seq: int,
        removed_tokens: int,
        summary_tokens: int,
    ) -> None:
        """压缩发生：记录 claim = removed - summary（节省的 token 数）。"""
        saved = removed_tokens - summary_tokens
        if saved <= 0:
            logger.debug(
                "compaction saved %d <= 0, skipping claim", saved
            )
            return
        self.claim = ShadowClaim(start_seq, end_seq, saved)
        logger.debug(
            "compaction claim: seq=[%d, %d], saved=%d",
            start_seq, end_seq, saved,
        )

    def on_replacement(
        self,
        start_seq: int,
        end_seq: int,
        new_tokens: int,
    ) -> int:
        """替换发生：消费 claim，更新 surface_tokens。返回实际增量。"""
        if (
            self.claim
            and self.claim.start_seq == start_seq
            and self.claim.end_seq == end_seq
        ):
            delta = new_tokens - self.claim.tokens
            self.surface_tokens += delta
            self.claim = None
            return delta
        old = self.surface_tokens
        self.surface_tokens = new_tokens
        return new_tokens - old

    def add(self, tokens: int) -> None:
        """新消息追加。"""
        if tokens > 0:
            self.surface_tokens += tokens

    def remove(self, tokens: int) -> None:
        """消息移除（非压缩场景）。"""
        if tokens > 0:
            self.surface_tokens = max(0, self.surface_tokens - tokens)

    def reset(self, total_tokens: int) -> None:
        """全量重置。"""
        self.surface_tokens = total_tokens
        self.claim = None


__all__ = [
    "ShadowClaim",
    "SurfaceTracker",
]
