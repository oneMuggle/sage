# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容，保留 typing 注解
"""会话级缓存浪费账本（P4-T2，pi cache-stats 移植）。

分工：
- ``prompt_cache_attribution``：只看**最近一对**主链路请求（上一轮→本轮）的
  命中/破坏归因；
- ``cache_warm_observation``：只统计 TTL 过期一类机会（上一轮确有命中且本轮
  gap > TTL）；
- 本模块：**全会话累计账本**——扫描相邻 usage 事件对，凡是上一轮 prompt 里
  本该命中缓存、本轮却被按全价重新计费的 token 都计入 ``missed_tokens``，
  并按原因（路由切换 / 缓存过期 / 历史改写 / 未知）分解、估算多花的美元、
  保留最近 miss 明细。口径移植自 pi ``core/cache-stats.ts``
  （``computeCacheWaste`` / ``detectMiss``）：

- ``hit = max(cache_read_tokens, cached_tokens)``；
- ``missed = min(prev.prompt, curr.prompt) - hit``；≤ 1024（noise floor）不计数；
- reported-cache 粘性门控：从未有 cache_read/cache_creation 活动的 provider
  不误报（无缓存上报能力的口径不被当成全 miss）；
- 区间内发生 compaction → 豁免（上下文合法改变，不是浪费）；
- 原因优先级：route_changed（模型/端点切换）→ ttl_expired（gap > TTL）→
  history_rewrite（prompt 缩水 < 80%）→ unknown；
- 成本：``missed_tokens × 输入价 × (1 − 0.1) / 1e6``（缓存读按输入价 10%
  计价，与 usage_tracker.CACHE_INPUT_PRICE_FACTOR 同口径；定价未知不累加）。

content-free：只读 usage_events 数值列，不接触消息正文。
"""

from __future__ import annotations

import logging
from bisect import bisect_right
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: 低于此 miss 量的对视为断点粒度噪声，不计数（pi NOISE_FLOOR_TOKENS）
NOISE_FLOOR_TOKENS = 1024
#: 观测窗口（最近 N 条主链路请求）
DEFAULT_LEDGER_WINDOW = 500
#: 明细保留的最近 miss 条数
MAX_MISS_DETAILS = 10
#: 原因键（by_reason 恒含全部四键）
REASON_KEYS = ("route_changed", "ttl_expired", "history_rewrite", "unknown")
#: 缓存读价格 = 输入价 × 该折扣（与 usage_tracker.CACHE_INPUT_PRICE_FACTOR 同口径）
_CACHE_READ_PRICE_FACTOR = 0.1
#: history rewrite 判定：本轮 prompt 少于上轮该比例
_HISTORY_REWRITE_RATIO = 0.8

__all__ = [
    "DEFAULT_LEDGER_WINDOW",
    "MAX_MISS_DETAILS",
    "NOISE_FLOOR_TOKENS",
    "REASON_KEYS",
    "load_session_cache_waste",
    "summarize_cache_waste",
]


def _int_field(sample: Dict[str, Any], name: str) -> int:
    try:
        value = sample.get(name)
        return int(value) if value is not None else 0
    except (TypeError, ValueError):
        return 0


def _hit_tokens(sample: Dict[str, Any]) -> int:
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


def _empty_ledger() -> Dict[str, Any]:
    return {
        "samples": 0,
        "miss_count": 0,
        "missed_tokens": 0,
        "missed_cost_usd": 0.0,
        "by_reason": {key: {"count": 0, "missed_tokens": 0} for key in REASON_KEYS},
        "misses": [],
    }


def summarize_cache_waste(
    samples: Sequence[Dict[str, Any]],
    compaction_times_ms: Sequence[int],
    ttl_seconds: int,
    *,
    pricing_lookup: Optional[Callable[[str], Optional[Tuple[float, float]]]] = None,
    noise_floor_tokens: int = NOISE_FLOOR_TOKENS,
    max_samples: int = DEFAULT_LEDGER_WINDOW,
    max_details: int = MAX_MISS_DETAILS,
) -> Dict[str, Any]:
    """统计会话相邻请求对里的缓存浪费（纯函数，content-free）。

    Args:
        samples: ``[{model, endpoint_id, prompt_tokens, cache_read_tokens,
            cache_creation_tokens, cached_tokens, created_at_ms}, ...]``
            （可乱序；按 created_at 排序后只看最近 ``max_samples`` 条）。
        compaction_times_ms: 会话压缩事件时间戳（毫秒，可乱序）。
        ttl_seconds: prompt cache TTL。
        pricing_lookup: ``model -> (input, output) /1M USD``（未知返回 None）；
            为 None 时不估算成本。
        noise_floor_tokens: miss 噪声地板（≤ 该值不计数）。
        max_samples: 观测窗口（最近 N 条请求）。
        max_details: ``misses`` 明细保留的最近条数（0 = 不保留明细）。
    """
    try:
        ttl = int(ttl_seconds)
    except (TypeError, ValueError):
        ttl = 300
    if ttl <= 0:
        ttl = 300
    try:
        floor = max(0, int(noise_floor_tokens))
    except (TypeError, ValueError):
        floor = NOISE_FLOOR_TOKENS
    try:
        limit = int(max_samples)
    except (TypeError, ValueError):
        limit = DEFAULT_LEDGER_WINDOW
    if limit <= 0:
        limit = DEFAULT_LEDGER_WINDOW
    try:
        detail_limit = max(0, int(max_details))
    except (TypeError, ValueError):
        detail_limit = MAX_MISS_DETAILS

    ordered: List[Dict[str, Any]] = [
        sample for sample in (samples or []) if isinstance(sample, dict)
    ]
    ordered.sort(key=lambda sample: _int_field(sample, "created_at_ms"))
    if len(ordered) > limit:
        ordered = ordered[-limit:]

    summary = _empty_ledger()
    summary["samples"] = len(ordered)
    if len(ordered) < 2:
        return summary

    compaction_times: List[int] = []
    for moment in compaction_times_ms or []:
        try:
            compaction_times.append(int(moment))
        except (TypeError, ValueError):
            continue
    compaction_times.sort()
    prev: Optional[Dict[str, Any]] = None
    for sample in ordered:
        prompt = _int_field(sample, "prompt_tokens")
        if prompt <= 0:
            continue
        hit = _hit_tokens(sample)
        # review M1：legacy 行可能只有 cached_tokens（cache_read=0），门控要
        # 用 hit（max 别名）+ cache_creation，与 _hit_tokens 口径一致。
        cache_activity = (
            hit + _int_field(sample, "cache_creation_tokens")
        ) > 0
        ts = _int_field(sample, "created_at_ms")
        model = str(sample.get("model") or "")
        endpoint = str(sample.get("endpoint_id") or "")
        # 从未报告过缓存活动的 provider：hit==0 不是 miss，不计数
        if (
            prev is not None
            and not (hit == 0 and not prev["reported_cache"])
            and not _has_compaction_between(compaction_times, prev["ts"], ts)
        ):
            missed = min(prev["prompt"], prompt) - hit
            if missed > floor:
                gap_ms = max(0, ts - prev["ts"])
                model_changed = prev["model"] != model
                endpoint_changed = prev["endpoint"] != endpoint
                if model_changed or endpoint_changed:
                    reason = "route_changed"
                elif gap_ms > ttl * 1000:
                    reason = "ttl_expired"
                elif prompt < prev["prompt"] * _HISTORY_REWRITE_RATIO:
                    reason = "history_rewrite"
                else:
                    reason = "unknown"
                summary["miss_count"] += 1
                summary["missed_tokens"] += missed
                bucket = summary["by_reason"][reason]
                bucket["count"] += 1
                bucket["missed_tokens"] += missed
                if pricing_lookup is not None:
                    pricing = pricing_lookup(model)
                    if pricing:
                        summary["missed_cost_usd"] += (
                            missed
                            * float(pricing[0])
                            * (1.0 - _CACHE_READ_PRICE_FACTOR)
                            / 1_000_000.0
                        )
                if detail_limit > 0:
                    summary["misses"].append(
                        {
                            "at_ms": ts,
                            "missed_tokens": missed,
                            "idle_seconds": round(gap_ms / 1000.0, 1),
                            "reason": reason,
                            "model_changed": model_changed,
                            "endpoint_changed": endpoint_changed,
                        }
                    )
                    overflow = len(summary["misses"]) - detail_limit
                    if overflow > 0:
                        del summary["misses"][:overflow]
        prev = {
            "prompt": prompt,
            "ts": ts,
            "model": model,
            "endpoint": endpoint,
            "reported_cache": (
                (prev["reported_cache"] if prev is not None else False)
                or cache_activity
            ),
        }
    summary["missed_cost_usd"] = round(summary["missed_cost_usd"], 6)
    return summary


def load_session_cache_waste(
    session_id: str, *, limit: int = DEFAULT_LEDGER_WINDOW
) -> Dict[str, Any]:
    """读 ``usage_events``（主链路行）+ ``compaction_events`` → 汇总账本。

    纯读侧统计（写路径零改动）；整函数 fail-open——任何失败（DB、TTL 解析、
    汇总/定价异常）都返回零值骨架，绝不抛错（``session_summary`` 直接调用）。
    """
    try:
        from backend.chat.prompt_cache_attribution import resolve_cache_ttl_seconds
        from backend.data.database import _SQLITE_LOCK, get_database

        ttl_seconds = resolve_cache_ttl_seconds()
        window = max(1, int(limit))
        with _SQLITE_LOCK:
            conn = get_database().get_connection()
            rows = conn.execute(
                "SELECT model, endpoint_id, prompt_tokens, cached_tokens,"
                " cache_read_tokens, cache_creation_tokens, created_at"
                " FROM usage_events WHERE session_id = ? AND task_id IS NULL"
                " ORDER BY created_at DESC LIMIT ?",
                (session_id, window),
            ).fetchall()
            samples = [
                {
                    "model": row["model"],
                    "endpoint_id": row["endpoint_id"],
                    "prompt_tokens": row["prompt_tokens"],
                    "cached_tokens": row["cached_tokens"],
                    "cache_read_tokens": row["cache_read_tokens"],
                    "cache_creation_tokens": row["cache_creation_tokens"],
                    "created_at_ms": row["created_at"],
                }
                for row in reversed(rows)
            ]
            compaction_times: List[int] = []
            if samples:
                compaction_times = [
                    int(row["created_at"])
                    for row in conn.execute(
                        "SELECT created_at FROM compaction_events"
                        " WHERE session_id = ? AND created_at >= ?"
                        " AND created_at <= ?",
                        (
                            session_id,
                            int(samples[0]["created_at_ms"] or 0),
                            int(samples[-1]["created_at_ms"] or 0),
                        ),
                    ).fetchall()
                ]
        pricing_lookup = None
        try:
            from backend.services.usage_tracker import pricing_for_model

            pricing_lookup = pricing_for_model
        except Exception:  # noqa: BLE001 — 定价不可用则不估算成本
            logger.debug("cache_waste_ledger: 定价不可用", exc_info=True)
        return summarize_cache_waste(
            samples,
            compaction_times,
            ttl_seconds,
            pricing_lookup=pricing_lookup,
            # review L1：窗口由 limit 决定（否则 limit>500 会被默认窗口静默截断）
            max_samples=window,
        )
    except Exception:  # noqa: BLE001 — 账本是增强信息，任何失败按空账本处理
        logger.debug("cache_waste_ledger: 读取失败", exc_info=True)
        return _empty_ledger()
