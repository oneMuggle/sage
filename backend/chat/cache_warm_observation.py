# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""cache warmer 观测（P2-E）：TTL 过期导致的缓存重编码机会统计。

hermes-agent 有 prompt cache warmer（TTL 前主动刷新）；sage 本批**只做
观测**：从同一会话相邻两条主链路 usage 记录量化"上一请求确证命中缓存、
本轮因 TTL 过期未命中"的场景（次数 / 本可命中的 token），作为是否值得
投入主动预热的决策输入。写路径零改动（纯读侧统计）。

口径（对齐 ``prompt_cache_attribution`` 的 TTL 归因）：

- 前提：上一请求 ``cache_hit > 0``（确证缓存在这个 provider / 模型上
  工作；无缓存报告的 provider 不会被误判为"过期机会"）；
- 本轮 ``cache_hit == 0`` 且间隔 ``gap > TTL``；
- 排除：模型切换、间隔内发生 compaction（``(prev, curr]`` 左开右闭）、
  prompt 缩水 < 80%（history rewrite）、prompt < 1024（低于可缓存下限）、
  非正间隔；
- ``near_expiry``：``gap <= TTL + margin``（margin 默认 ``min(TTL, 120)s``）
  —— "一次 keep-alive 大概率能救回"的启发式上界；
- ``missed_tokens``：``max(0, min(prev.prompt, curr.prompt) - curr_hit)``
  （pi 的 cache-stats 公式；curr_hit 为 0 时即两边较小值）。
"""

from __future__ import annotations

from bisect import bisect_right
from typing import Any, Dict, List, Optional, Sequence

#: 低于此 prompt token 数的请求不参与（低于可缓存下限）
CACHEABLE_MIN_PROMPT_TOKENS = 1024
#: 默认观测窗口（最近 N 条主链路请求）
DEFAULT_OBSERVATION_WINDOW = 500
#: 近到期窗口上限（秒）：margin = min(TTL, 该值)
NEAR_EXPIRY_MARGIN_CAP_SECONDS = 120
#: history rewrite 判定：本轮 prompt 少于上轮该比例时排除
_HISTORY_REWRITE_RATIO = 0.8

__all__ = [
    "CACHEABLE_MIN_PROMPT_TOKENS",
    "DEFAULT_OBSERVATION_WINDOW",
    "NEAR_EXPIRY_MARGIN_CAP_SECONDS",
    "summarize_warm_opportunities",
]


def _int_field(sample: Dict[str, Any], name: str) -> int:
    try:
        value = sample.get(name)
        return int(value) if value is not None else 0
    except (TypeError, ValueError):
        return 0


def _hit_tokens(sample: Dict[str, Any]) -> int:
    """单条 usage 的缓存命中 token（cache_read 优先，cached 回退）。"""
    return max(
        _int_field(sample, "cache_read_tokens"),
        _int_field(sample, "cached_tokens"),
    )


def _has_compaction_between(
    compaction_times_ms: Sequence[int], start_ms: int, end_ms: int
) -> bool:
    """``(start_ms, end_ms]`` 窗口内是否存在压缩事件（左开右闭）。"""
    left = bisect_right(compaction_times_ms, start_ms)
    right = bisect_right(compaction_times_ms, end_ms)
    return right > left


def _empty_summary(ttl_seconds: int, margin_seconds: int) -> Dict[str, Any]:
    return {
        "ttl_seconds": ttl_seconds,
        "near_expiry_margin_seconds": margin_seconds,
        "samples": 0,
        "hit_evidence_samples": 0,
        "ttl_expired_count": 0,
        "near_expiry_count": 0,
        "missed_tokens": 0,
        "missed_tokens_near_expiry": 0,
    }


def summarize_warm_opportunities(
    samples: Sequence[Dict[str, Any]],
    compaction_times_ms: Sequence[int],
    ttl_seconds: int,
    margin_seconds: Optional[int] = None,
    max_samples: int = DEFAULT_OBSERVATION_WINDOW,
) -> Dict[str, Any]:
    """统计相邻 usage 事件对中的 TTL 过期机会（纯函数，content-free）。

    Args:
        samples: ``[{model, prompt_tokens, cache_read_tokens, cached_tokens,
            created_at_ms}, ...]``（可乱序；按 created_at 排序后只看最近
            ``max_samples`` 条）。
        compaction_times_ms: 会话压缩事件时间戳（毫秒，可乱序）。
        ttl_seconds: prompt cache TTL。
        margin_seconds: 近到期窗口；None → ``min(ttl, 120)``。
        max_samples: 观测窗口（最近 N 条请求）。

    Returns:
        见模块 docstring 的指标字典；样本不足时返回零值骨架。
    """
    try:
        ttl = int(ttl_seconds)
    except (TypeError, ValueError):
        ttl = 300
    if ttl <= 0:
        ttl = 300
    margin = min(ttl, NEAR_EXPIRY_MARGIN_CAP_SECONDS)
    if margin_seconds is not None:
        try:
            margin = max(0, int(margin_seconds))
        except (TypeError, ValueError):
            margin = min(ttl, NEAR_EXPIRY_MARGIN_CAP_SECONDS)

    ordered: List[Dict[str, Any]] = [
        sample for sample in (samples or []) if isinstance(sample, dict)
    ]
    ordered.sort(key=lambda sample: _int_field(sample, "created_at_ms"))
    try:
        limit = int(max_samples)
    except (TypeError, ValueError):
        limit = DEFAULT_OBSERVATION_WINDOW
    if limit <= 0:
        limit = DEFAULT_OBSERVATION_WINDOW
    if len(ordered) > limit:
        ordered = ordered[-limit:]

    summary = _empty_summary(ttl, margin)
    summary["samples"] = len(ordered)
    if len(ordered) < 2:
        return summary

    summary["hit_evidence_samples"] = sum(
        1 for sample in ordered if _hit_tokens(sample) > 0
    )
    compaction_times = sorted(
        int(moment) for moment in (compaction_times_ms or [])
    )

    for index in range(1, len(ordered)):
        previous = ordered[index - 1]
        current = ordered[index]
        prev_ts = _int_field(previous, "created_at_ms")
        curr_ts = _int_field(current, "created_at_ms")
        gap_ms = curr_ts - prev_ts
        if gap_ms <= 0:
            continue
        if str(previous.get("model") or "") != str(current.get("model") or ""):
            continue
        # P2-G：endpoint 切换即缓存域切换（同模型不同路由缓存独立）。
        if str(previous.get("endpoint_id") or "") != str(
            current.get("endpoint_id") or ""
        ):
            continue
        prev_prompt = _int_field(previous, "prompt_tokens")
        curr_prompt = _int_field(current, "prompt_tokens")
        if curr_prompt < CACHEABLE_MIN_PROMPT_TOKENS:
            continue
        if prev_prompt > 0 and curr_prompt < prev_prompt * _HISTORY_REWRITE_RATIO:
            continue
        if _hit_tokens(previous) <= 0:
            continue
        if _has_compaction_between(compaction_times, prev_ts, curr_ts):
            continue
        if _hit_tokens(current) > 0:
            continue
        gap_seconds = gap_ms / 1000.0
        if gap_seconds <= ttl:
            continue
        missed = max(0, min(prev_prompt, curr_prompt) - _hit_tokens(current))
        summary["ttl_expired_count"] += 1
        summary["missed_tokens"] += missed
        if gap_seconds <= ttl + margin:
            summary["near_expiry_count"] += 1
            summary["missed_tokens_near_expiry"] += missed
    return summary
