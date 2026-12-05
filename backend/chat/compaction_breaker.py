"""压缩熔断器（H3，P0 冷却半开修复）。

借鉴 ZCode compact/policy.ts MAX_CONSECUTIVE_AUTOCOMPACT_FAILURES = 3。
连续 N 次 LLM 压缩失败后熔断、跳过 LLM 调用；冷却窗口结束后半开放行
一次探测，避免进程内永久熔断（修复前一旦打开直到重启都无法恢复）。
"""

from __future__ import annotations

import time
from typing import Optional


class CompactionCircuitBreaker:
    """连续失败计数器，达到上限后熔断，冷却期满后半开放行一次。"""

    MAX_FAILURES: int = 3
    DEFAULT_COOLDOWN_SECONDS: float = 300.0

    def __init__(self, cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS) -> None:
        self.cooldown_seconds = cooldown_seconds
        self._consecutive_failures: int = 0
        self._opened_at: Optional[float] = None

    def record_failure(self, now: Optional[float] = None) -> None:
        self._consecutive_failures += 1
        if (
            self._consecutive_failures >= self.MAX_FAILURES
            and self._opened_at is None
        ):
            self._opened_at = time.monotonic() if now is None else now

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None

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

    def reset(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None


#: 模块级单例（per-process）。所有压缩调用共享同一熔断状态。
circuit_breaker = CompactionCircuitBreaker()


__all__ = ["CompactionCircuitBreaker", "circuit_breaker"]
