# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""证据化 prompt cache 时钟（P2-B，hermes cache clock 的 sage 简化版）。

P2-A 用"距上次响应 < TTL"近似缓存温热；但若 provider 从不缓存，跳过
tail_demotion 只会白白推迟压缩。这里记录每次响应 usage 的缓存证据：

- ``proven``：观测到 ``cached_tokens > 0``（确实命中过）且 TTL 内 → 暖；
- ``cold``：曾有命中证据、但最近一次响应命中为 0（TTL 内检测到 break）→ 冷；
- ``assumed``：从未观测到命中（provider 可能不报告/未命中）但 TTL 内 →
  沿用 P2-A 的保守假设判暖；
- ``unknown``：从未观测到任何 usage → 冷。

只读数值列（usage），不接触消息正文。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Dict, Optional


def _read_cache_tokens(usage: Any) -> int:
    """从 usage 字典归一缓存命中 token（兼容三种主流形态）。"""
    if not isinstance(usage, dict):
        return 0
    for key in ("cached_tokens", "cache_read", "cache_read_input_tokens"):
        value = usage.get(key)
        if isinstance(value, (int, float)) and value > 0:  # noqa: UP038 — py38 兼容
            return int(value)
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        value = details.get("cached_tokens")
        if isinstance(value, (int, float)) and value > 0:  # noqa: UP038 — py38 兼容
            return int(value)
    return 0


@dataclass(frozen=True)
class CacheWindow:
    """当前缓存窗口的只读快照。"""

    warm: bool
    confidence: str  # proven | cold | assumed | unknown
    last_touch: Optional[float] = None
    #: 暖时为 ``last_touch + ttl``（monotonic），否则 None
    guaranteed_until: Optional[float] = None


class CacheClock:
    """逐（run 级）缓存证据时钟。P2-B。"""

    def __init__(self, ttl_seconds: Optional[int] = None) -> None:
        self._ttl_override = ttl_seconds
        self._last_touch: Optional[float] = None
        self._last_read_tokens: int = 0
        self._ever_had_evidence: bool = False
        #: P2-G：路由键（provider|base_url|model）。变化即视为不同缓存域，
        #: 旧路由的证据（proven/cold）不能沿用。
        self._route_key: Optional[str] = None

    def _ttl(self) -> int:
        if self._ttl_override is not None:
            return max(1, int(self._ttl_override))
        from backend.chat.prompt_cache_attribution import (
            resolve_cache_ttl_seconds,
        )

        return resolve_cache_ttl_seconds()

    def observe(
        self,
        usage: Optional[Dict[str, Any]],
        *,
        now_monotonic: Optional[float] = None,
        route_key: Optional[str] = None,
    ) -> None:
        """记录一次响应的缓存证据（非 dict / None 忽略）。

        P2-G：给定 ``route_key`` 且与上次不同 → 先清空旧路由的证据
        （不同 endpoint/model 的缓存互相独立，沿用会把新路由的"未知"
        误判成旧路由的冷/暖）。
        """
        if route_key is not None:
            if self._route_key is not None and route_key != self._route_key:
                self._last_touch = None
                self._last_read_tokens = 0
                self._ever_had_evidence = False
            self._route_key = route_key
        if not isinstance(usage, dict):
            return
        current = (
            time.monotonic() if now_monotonic is None else float(now_monotonic)
        )
        read_tokens = _read_cache_tokens(usage)
        self._last_touch = current
        self._last_read_tokens = read_tokens
        if read_tokens > 0:
            self._ever_had_evidence = True

    def cache_window(self, now_monotonic: Optional[float] = None) -> CacheWindow:
        """返回当前窗口快照（TTL 内与否 + 置信度）。"""
        if self._last_touch is None:
            return CacheWindow(warm=False, confidence="unknown")
        current = (
            time.monotonic() if now_monotonic is None else float(now_monotonic)
        )
        ttl = self._ttl()
        within_ttl = (current - self._last_touch) < ttl
        if self._ever_had_evidence and self._last_read_tokens > 0:
            confidence = "proven"
            warm = within_ttl
        elif self._ever_had_evidence:
            confidence = "cold"
            warm = False
        else:
            confidence = "assumed"
            warm = within_ttl
        guaranteed = (
            self._last_touch + ttl if warm else None
        )
        return CacheWindow(
            warm=warm,
            confidence=confidence,
            last_touch=self._last_touch,
            guaranteed_until=guaranteed,
        )

    def reset(self) -> None:
        self._last_touch = None
        self._last_read_tokens = 0
        self._ever_had_evidence = False


__all__ = ["CacheClock", "CacheWindow"]
