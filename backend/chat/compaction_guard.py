"""压缩防循环守卫（M3 Rapid Refill 防护）。

从 ``backend/chat/compaction.py`` 拆出，使主模块保持在架构棘轮 800 行以内。
对标 ZCode 的 rapid refill protection：压缩后模型可能快速消耗 token
再次触发压缩，形成"压缩→生成→再压缩"的死循环——本守卫提供冷却期
与滑动窗口两道防线。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import List, Optional

#: 压缩冷却期（秒）。压缩成功后这段时间内不再触发 LLM 压缩。
DEFAULT_COMPACT_COOLDOWN_SECONDS = 30.0

#: 滑动窗口内连续压缩次数超过此值 → 疑似死循环。
DEFAULT_MAX_RECENT_COMPACTIONS = 3

#: 滑动窗口长度（秒）。
DEFAULT_RECENT_WINDOW_SECONDS = 300.0

#: 连续"快速回填"压缩次数达到该值后，LLM 摘要被拦截并改走确定性 floor
#: （对标 ZCode rapid-refill protection 的 MAX_CONSECUTIVE_RAPID_REFILLS）。
DEFAULT_MAX_CONSECUTIVE_RAPID_REFILLS = 3


@dataclass
class CompactionGuard:
    """压缩防循环守卫（M3：Rapid Refill 防护）。

    对标 ZCode 的 rapid refill protection：压缩后模型可能快速消耗 token
    再次触发压缩，形成"压缩→生成→再压缩"的死循环——既浪费 LLM 调用，
    又持续损失上下文。本守卫提供两道防线：

    - **冷却期**：压缩成功后 ``cooldown_seconds`` 内不再触发压缩；
    - **连续压缩检测**：滑动窗口内压缩次数超阈值时判定为疑似死循环。

    本类是**纯状态容器**，不含 I/O，可安全地跨轮次复用。
    """

    cooldown_seconds: float = DEFAULT_COMPACT_COOLDOWN_SECONDS
    max_recent_compactions: int = DEFAULT_MAX_RECENT_COMPACTIONS
    window_seconds: float = DEFAULT_RECENT_WINDOW_SECONDS
    max_consecutive_rapid_refills: int = DEFAULT_MAX_CONSECUTIVE_RAPID_REFILLS
    #: 连续"快速回填"压缩次数（距上次压缩 < 冷却期）。非快速压缩清零。
    consecutive_rapid_refills: int = 0
    _last_compact_at: float = 0.0
    _recent: List[float] = field(default_factory=list)

    def _elapsed_since_last(self, now: Optional[float] = None) -> Optional[float]:
        """距上次压缩经过的秒数；从未压缩过则返回 ``None``。"""
        current = now if now is not None else time.time()
        if not self._last_compact_at:
            return None
        return current - self._last_compact_at

    def rapid_refill(self, now: Optional[float] = None) -> bool:
        """距上次压缩是否不足冷却期（上下文被快速回填）。

        Args:
            now: 当前时间戳（秒）。缺省取系统时间。

        Returns:
            True 表示刚刚压缩过、上下文又被快速填满。
        """
        elapsed = self._elapsed_since_last(now)
        if elapsed is None:
            return False
        return elapsed < self.cooldown_seconds

    def should_skip(self, now: Optional[float] = None) -> Optional[str]:
        """判断本次压缩是否应被跳过。

        Args:
            now: 当前时间戳（秒，``time.time()`` 口径）。缺省取系统时间。

        Returns:
            跳过原因字符串；``None`` 表示可以压缩。
        """
        if self.rapid_refill(now):
            elapsed = self._elapsed_since_last(now) or 0.0
            return (
                f"压缩冷却期未过（{elapsed:.1f}s < "
                f"{self.cooldown_seconds:.1f}s）"
            )
        return None

    def record(self, now: Optional[float] = None) -> None:
        """记录一次压缩，并更新"连续快速回填"计数。

        距上次压缩不足冷却期的压缩记为一次快速回填（计数 +1）；间隔超过
        冷却期说明上下文恢复到了正常节奏，计数清零。

        Args:
            now: 当前时间戳（秒）。缺省取系统时间。
        """
        current = now if now is not None else time.time()
        if self._last_compact_at and (
            current - self._last_compact_at
        ) < self.cooldown_seconds:
            self.consecutive_rapid_refills += 1
        else:
            self.consecutive_rapid_refills = 0
        self._last_compact_at = current
        self._recent.append(current)

    def llm_blocked_reason(self, now: Optional[float] = None) -> Optional[str]:
        """判断本次压缩是否应拦截 LLM 摘要（P0：从告警升级为拦截）。

        与 :meth:`should_skip` 的区别：本方法是**生产压缩路径**的拦截
        判定，返回机器可读的原因码，调用方据此降级到零 LLM 的确定性
        floor（而不是"什么都不做"——那样会让超预算上下文直进请求）。

        Returns:
            ``"rapid_refill"``：连续快速回填已达上限，建议用户新开会话；
            ``"cooldown"``：距上次压缩不足冷却期；
            ``None``：允许 LLM 摘要。
        """
        if not self.rapid_refill(now):
            return None
        if self.consecutive_rapid_refills >= self.max_consecutive_rapid_refills:
            return "rapid_refill"
        return "cooldown"

    def is_looping(self, now: Optional[float] = None) -> bool:
        """滑动窗口内压缩次数是否超过阈值（疑似死循环）。

        Args:
            now: 当前时间戳（秒）。缺省取系统时间。

        Returns:
            True 表示疑似"压缩→生成→再压缩"死循环。
        """
        current = now if now is not None else time.time()
        cutoff = current - self.window_seconds
        self._recent = [ts for ts in self._recent if ts > cutoff]
        return len(self._recent) > self.max_recent_compactions

    def reset(self) -> None:
        """清空守卫状态（新会话开始时调用）。"""
        self._last_compact_at = 0.0
        self._recent = []
        self.consecutive_rapid_refills = 0


__all__ = [
    "DEFAULT_COMPACT_COOLDOWN_SECONDS",
    "DEFAULT_MAX_CONSECUTIVE_RAPID_REFILLS",
    "DEFAULT_MAX_RECENT_COMPACTIONS",
    "DEFAULT_RECENT_WINDOW_SECONDS",
    "CompactionGuard",
]
