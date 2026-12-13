"""压缩熔断器（H3，P0 冷却半开修复；P1-A 冷却阶梯）。

借鉴 ZCode ``MAX_CONSECUTIVE_AUTOCOMPACT_FAILURES = 3``。连续 N 次 LLM
压缩失败后熔断、跳过 LLM 调用；冷却期满后半开放行一次探测，避免进程内
永久熔断（修复前一旦打开直到重启都无法恢复）。

P1-A：冷却从固定 300s 改为阶梯 60s → 300s → 900s（对标 hermes
``_TIMEOUT_COOLDOWN_LADDER``）——首轮故障更快恢复，反复失败才逐档加长。
显式传入 ``cooldown_seconds`` 时保持旧的固定冷却语义（测试/特殊场景）。
"""

from __future__ import annotations

import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)

#: P1-A 冷却阶梯（秒）：第 N 次熔断使用 ``ladder[min(N-1, 2)]``。
COOLDOWN_LADDER = (60.0, 300.0, 900.0)

#: 兼容旧引用：原有固定冷却常量（显式传参时沿用）。
DEFAULT_COOLDOWN_SECONDS = 300.0


def classify_failure(exc: BaseException) -> str:
    """失败分类（仅用于日志与后续策略，不改变熔断阈值）。

    Returns:
        ``"timeout" | "rate_limit" | "terminal" | "other"``
    """
    name = type(exc).__name__.lower()
    message = str(exc).lower()
    if (
        "timeout" in name
        or "timeout" in message
        or "timed out" in message
        or "time out" in message
    ):
        return "timeout"
    if (
        "429" in message
        or "overload" in message
        or "rate limit" in message
        or "too many requests" in message
    ):
        return "rate_limit"
    if any(
        token in message
        for token in ("401", "403", "auth", "quota", "unauthorized", "forbidden")
    ):
        return "terminal"
    return "other"


class CompactionCircuitBreaker:
    """连续失败计数器，达到上限后熔断，冷却期满后半开放行一次。"""

    MAX_FAILURES: int = 3

    def __init__(self, cooldown_seconds: Optional[float] = None) -> None:
        #: 显式覆盖（None 表示使用 P1-A 冷却阶梯）。
        self._cooldown_override = cooldown_seconds
        self._consecutive_failures: int = 0
        self._opened_at: Optional[float] = None
        self._open_count: int = 0

    @property
    def cooldown_seconds(self) -> float:
        if self._cooldown_override is not None:
            return float(self._cooldown_override)
        index = min(max(0, self._open_count - 1), len(COOLDOWN_LADDER) - 1)
        return COOLDOWN_LADDER[index]

    def record_failure(
        self, failure_kind: str = "other", now: Optional[float] = None
    ) -> None:
        self._consecutive_failures += 1
        if (
            self._consecutive_failures >= self.MAX_FAILURES
            and self._opened_at is None
        ):
            self._opened_at = time.monotonic() if now is None else now
            self._open_count += 1
            logger.info(
                "压缩熔断打开（第 %d 次，kind=%s，冷却 %.0fs）",
                self._open_count,
                failure_kind,
                self.cooldown_seconds,
            )

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None
        self._open_count = 0

    def is_open(self, now: Optional[float] = None) -> bool:
        """True 表示熔断中（应跳过 LLM）。冷却期满返回 False 并半开。"""
        if self._consecutive_failures < self.MAX_FAILURES:
            return False
        current = time.monotonic() if now is None else now
        opened_at = self._opened_at if self._opened_at is not None else current
        if current - opened_at < self.cooldown_seconds:
            return True
        # 冷却期满：放行一次探测；若再失败需重新累计 MAX_FAILURES 次
        self._consecutive_failures = 0
        self._opened_at = None
        return False

    @property
    def failure_count(self) -> int:
        return self._consecutive_failures

    @property
    def open_count(self) -> int:
        """熔断累计打开次数（阶梯档位依据）。"""
        return self._open_count

    def reset(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None
        self._open_count = 0


#: 模块级单例（per-process）。所有压缩调用共享同一熔断状态。
circuit_breaker = CompactionCircuitBreaker()


__all__ = [
    "COOLDOWN_LADDER",
    "DEFAULT_COOLDOWN_SECONDS",
    "CompactionCircuitBreaker",
    "circuit_breaker",
    "classify_failure",
]
