"""Prompt cache 破坏归因（P2）。

基于两次连续主链路请求的 usage_events 数值（prompt_tokens / cache_read /
cached_tokens / created_at）与压缩事件时间，判断缓存是否命中、破坏原因。
只读数值列——content-free，不接触消息正文。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict

MIN_PROMPT_TOKENS_FOR_CACHE = 1024
BREAK_DROP_RATIO = 0.5
DEFAULT_TTL_SECONDS = 300
#: P2-A: 缓存 TTL 的 env 覆盖键（与 usage_tracker 的归因口径一致）
ENV_CACHE_TTL_SECONDS = "SAGE_PROMPT_CACHE_TTL_SECONDS"


def resolve_cache_ttl_seconds() -> int:
    """当前生效的 prompt cache TTL（秒）：env 覆盖 > 默认 300。

    P2-A：agent 用它在"上一轮响应仍在 TTL 内"时判定缓存大概率温热，
    从而避免为小回收改写历史前缀。
    """
    raw = os.environ.get(ENV_CACHE_TTL_SECONDS, "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return DEFAULT_TTL_SECONDS


@dataclass(frozen=True)
class CacheSample:
    prompt_tokens: int
    cache_read_tokens: int
    cached_tokens: int
    created_at_ms: int

    @property
    def cache_hit_tokens(self) -> int:
        return max(int(self.cache_read_tokens), int(self.cached_tokens))


def attribute_cache_break(
    previous: CacheSample,
    current: CacheSample,
    *,
    compaction_between: bool = False,
    prefix_drifted: bool = False,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
) -> Dict[str, Any]:
    """返回 ``{"kind", "reason", "gap_seconds", "previous_cache_hit",
    "current_cache_hit"}``。kind: warm / break / small_prompt。

    破坏原因判定顺序：``compaction → ttl_expired → history_rewrite →
    prefix_drift → unknown``。历史改写是比前缀变化更强的解释；``unknown``
    是兜底。``prefix_drifted`` 来自 ``backend.chat.prefix_stability`` 的
    逐会话漂移检测（头部 system / 工具 schema 的指纹变化）。
    """
    gap_seconds = max(
        0.0, (current.created_at_ms - previous.created_at_ms) / 1000.0
    )
    prev_hit = previous.cache_hit_tokens
    curr_hit = current.cache_hit_tokens
    result: Dict[str, Any] = {
        "kind": "warm",
        "reason": None,
        "gap_seconds": round(gap_seconds, 1),
        "previous_cache_hit": prev_hit,
        "current_cache_hit": curr_hit,
    }
    if current.prompt_tokens < MIN_PROMPT_TOKENS_FOR_CACHE:
        result["kind"] = "small_prompt"
        return result
    if curr_hit > 0 and curr_hit >= prev_hit * BREAK_DROP_RATIO:
        return result
    result["kind"] = "break"
    if compaction_between:
        result["reason"] = "compaction"
    elif gap_seconds > ttl_seconds:
        result["reason"] = "ttl_expired"
    elif current.prompt_tokens < previous.prompt_tokens * 0.8:
        result["reason"] = "history_rewrite"
    elif prefix_drifted:
        result["reason"] = "prefix_drift"
    else:
        result["reason"] = "unknown"
    return result


__all__ = [
    "CacheSample",
    "DEFAULT_TTL_SECONDS",
    "ENV_CACHE_TTL_SECONDS",
    "attribute_cache_break",
    "resolve_cache_ttl_seconds",
]
