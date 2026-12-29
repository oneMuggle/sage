"""LLM 用量追踪与成本估算 (M6 生态扩展)。

设计改编自 claw-code ``rust/crates/runtime/src/usage.rs``
(TokenUsage / UsageTracker / pricing_for_model / estimate_cost_usd)。

有意只做内存态 (YAGNI: 不新增 DB 表):
- 最近 ``RECORD_CAP`` 条 UsageRecord 的 ring buffer;
- 按日 (本地 YYYY-MM-DD) 与按模型两个聚合字典。

模块级单例 ``usage_tracker`` 供 LLMClient 与 /api/v1/usage 共享。
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional, Tuple

from backend.chat.cache_waste_ledger import load_session_cache_waste

logger = logging.getLogger(__name__)

RECORD_CAP = 1000

# RT23 (round23): 编排子任务级 token 归因 —— dispatcher 在子任务执行前设置
# ContextVar，_persist 落库时自动携带 task_id（随 asyncio 任务树传播，无需改接口）。
current_task_id: ContextVar = ContextVar("current_task_id", default=None)


def set_current_task_id(task_id: Optional[str]) -> None:
    """设置 / 清除当前任务归因 ID（dispatcher 在子任务启停时调用）。"""
    current_task_id.set(task_id)


# M4.3b (2026-11-23): 编排 run 级归因 —— 与 task_id 同源设置，_persist
# 落库时携带 run_id，支撑 run 级成本汇总与历史回看。
current_run_id: ContextVar = ContextVar("current_run_id", default=None)


def set_current_run_id(run_id: Optional[str]) -> None:
    """设置 / 清除当前编排 run 归因 ID（dispatcher 在子任务启停时调用）。"""
    current_run_id.set(run_id)


# 每百万 token 的美元定价: (input, output)。键按最长前缀优先匹配
# (lowercased 模型名), 未知模型 → 成本 None。
# 数据来源: 各厂商公开定价 (2026-07), 仅用于估算。
PRICING_PER_MILLION_TOKENS: Dict[str, Tuple[float, float]] = {
    # OpenAI
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-3.5-turbo": (0.50, 1.50),
    "o3-mini": (1.10, 4.40),
    "o3": (2.00, 8.00),
    # Anthropic 家族前缀
    "claude-opus": (15.00, 75.00),
    "claude-sonnet": (3.00, 15.00),
    "claude-haiku": (0.80, 4.00),
    # DeepSeek
    "deepseek-reasoner": (0.55, 2.19),
    "deepseek-chat": (0.27, 1.10),
    # Gemini
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.0-flash": (0.10, 0.40),
}


#: 缓存命中 token 的计价折扣（L4）: OpenAI cached / DeepSeek hit / Anthropic
#: cache-read 均为全价输入的 10% 左右, 统一按 0.1 折算估算。
CACHE_INPUT_PRICE_FACTOR = 0.1

#: 写入缓存 token 的计价溢价（P2-G）: Anthropic 5m ephemeral 写为输入价
#: 1.25×（1h 写为 2×，这里不区分档位、按 5m 保守估算）。
CACHE_WRITE_PRICE_FACTOR = 1.25


@dataclass(frozen=True)
class PriceSnapshot:
    """Task 5: Immutable pricing snapshot captured at request start.

    Uses string prices to avoid Decimal serialization complexity.
    method is always 'basic_io' for the first version.
    """

    input_per_million: Optional[str] = None
    output_per_million: Optional[str] = None
    scope: str = ""
    revision: int = 0
    source: str = ""
    currency: str = "USD"
    method: str = "basic_io"
    computed_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "input_per_million": self.input_per_million,
            "output_per_million": self.output_per_million,
            "scope": self.scope,
            "revision": self.revision,
            "source": self.source,
            "currency": self.currency,
            "method": self.method,
            "computed_at": self.computed_at,
        }


def pricing_for_model(model: str) -> Optional[Tuple[float, float]]:
    """返回模型的 (input, output) USD/1M 定价; 未知模型 → None。

    先精确匹配, 再最长前缀匹配 (让 ``gpt-4o-mini`` 优先于 ``gpt-4o``,
    ``claude-sonnet-4-20250514`` 命中 ``claude-sonnet``)。
    """
    if not model:
        return None
    normalized = model.strip().lower()
    if normalized in PRICING_PER_MILLION_TOKENS:
        return PRICING_PER_MILLION_TOKENS[normalized]
    best: Optional[str] = None
    for key in PRICING_PER_MILLION_TOKENS:
        if normalized.startswith(key) and (best is None or len(key) > len(best)):
            best = key
    if best is None:
        return None
    return PRICING_PER_MILLION_TOKENS[best]


def estimate_cost_usd(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cached_tokens: int = 0,
    cache_creation_tokens: int = 0,
) -> Optional[float]:
    """估算单次请求的美元成本; 未知模型 → None。

    L4: ``cached_tokens`` 是 prompt 中命中缓存的部分（各家 usage 口径中
    prompt_tokens 已含命中）——命中部分按缓存价（全价输入 × 0.1）折算。
    P2-G: ``cache_creation_tokens`` 是 prompt 中**写入缓存**的部分，
    按输入价 × 1.25 计；两者都从全价输入中拆出，不重复计费
    （OpenAI 兼容语义；Anthropic 原生 creation 独立于 prompt 的情形由
    上游按 prompt 口径归一后再进入本函数）。
    """
    pricing = pricing_for_model(model)
    if pricing is None:
        return None
    prompt = max(0, int(prompt_tokens))
    cached = max(0, min(int(cached_tokens), prompt))
    creation = max(0, min(int(cache_creation_tokens), prompt - cached))
    uncached = prompt - cached - creation
    input_cost = uncached / 1_000_000.0 * pricing[0]
    cached_cost = cached / 1_000_000.0 * pricing[0] * CACHE_INPUT_PRICE_FACTOR
    write_cost = creation / 1_000_000.0 * pricing[0] * CACHE_WRITE_PRICE_FACTOR
    output_cost = int(completion_tokens) / 1_000_000.0 * pricing[1]
    return round(input_cost + cached_cost + write_cost + output_cost, 8)


@dataclass
class UsageRecord:
    """一次 LLM 用量记录。"""

    model: str
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: Optional[float]
    at: str  # ISO-8601 (UTC)
    cached_tokens: int = 0  # L4: prompt 中命中缓存的部分（兼容旧字段）
    # L8 (2026-09-09 PR-A): cache 维度拆分 — Anthropic cache_read 命中极便宜
    # 而 cache_creation 略贵，合并展示无法判断 prompt cache 利用率。
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    # L8 (2026-09-09 PR-C): 流式首字节延迟与总延迟 — None 表示未采样
    # (同步调用 / 旧调用方), 避免与 0 歧义。
    first_token_ms: Optional[int] = None
    latency_ms: Optional[int] = None
    # Task 5 (2026-09-15): endpoint identity and immutable pricing snapshot.
    endpoint_id: Optional[str] = None
    price_snapshot: Optional[PriceSnapshot] = None
    # 上下文分类明细快照 (backend.chat.context_breakdown 结构); None = 未采集
    context_breakdown: Optional[Dict[str, Any]] = None


def _empty_bucket() -> Dict[str, Any]:
    return {
        "requests": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "cached_tokens": 0,
        "cache_read_tokens": 0,
        "cache_creation_tokens": 0,
        "estimated_cost_usd": None,
        # Task 5 (2026-09-15): count of requests with known/unknown cost.
        # Supports has_partial_estimates flag — surfaces when catalog pricing
        # only covers some of the requests in the range.
        "known_requests": 0,
        "unknown_requests": 0,
    }


def _accumulate(
    bucket: Dict[str, Any],
    prompt_tokens: int,
    completion_tokens: int,
    cost: Optional[float],
    cached_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
) -> None:
    bucket["requests"] += 1
    bucket["prompt_tokens"] += prompt_tokens
    bucket["completion_tokens"] += completion_tokens
    bucket["cached_tokens"] += cached_tokens
    bucket["cache_read_tokens"] += cache_read_tokens
    bucket["cache_creation_tokens"] += cache_creation_tokens
    if cost is not None:
        base = bucket["estimated_cost_usd"] or 0.0
        bucket["estimated_cost_usd"] = round(base + cost, 8)
        bucket["known_requests"] = int(bucket.get("known_requests") or 0) + 1
    else:
        bucket["unknown_requests"] = int(bucket.get("unknown_requests") or 0) + 1



def _cost_from_snapshot(
    snap: PriceSnapshot, prompt_tokens: int, output_tokens: int
) -> Optional[float]:
    """Calculate basic_io cost from a PriceSnapshot. No cache discount."""
    if snap.input_per_million is None or snap.output_per_million is None:
        return None
    try:
        inp = float(snap.input_per_million)
        out = float(snap.output_per_million)
    except (TypeError, ValueError):
        return None
    return round(
        (inp * int(prompt_tokens) + out * int(output_tokens)) / 1_000_000, 8
    )


class UsageTracker:
    """内存态用量追踪器 (线程安全)。"""

    def __init__(self, cap: int = RECORD_CAP) -> None:
        self._records: Deque[UsageRecord] = deque(maxlen=cap)
        self._by_model: Dict[str, Dict[str, Any]] = {}
        self._daily: Dict[str, Dict[str, Any]] = {}
        self._totals: Dict[str, Any] = _empty_bucket()
        self._lock = threading.Lock()

    def record(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        session_id: Optional[str] = None,
        cached_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_creation_tokens: int = 0,
        first_token_ms: Optional[int] = None,
        latency_ms: Optional[int] = None,
        endpoint_id: Optional[str] = None,
        price_snapshot: Optional[PriceSnapshot] = None,
        context_breakdown: Optional[Dict[str, Any]] = None,
    ) -> UsageRecord:
        """记录一次 LLM 调用; 返回生成的 UsageRecord。

        L8 (批次 C): 同步 best-effort 落库 (usage_events 表, 带会话维度),
        失败只 debug 日志——内存聚合与调用方永不受 DB 故障影响。
        L4: ``cached_tokens`` 参与缓存价成本折算并随记录持久化。
        L8 PR-A (2026-09-09): ``cache_read_tokens`` / ``cache_creation_tokens``
        拆分进入聚合与落库——Anthropic cache_read 命中极便宜，cache_creation
        略贵，合并展示无法判断 prompt cache 利用率。
        """
        cached = max(0, int(cached_tokens or 0))
        read = max(0, int(cache_read_tokens or 0))
        creation = max(0, int(cache_creation_tokens or 0))
        # 兼容旧调用方: cached_tokens 是读命中别名（P2-G：与写缓存并存也不丢）。
        if cached and not read:
            read = cached
        # Task 5: Use price_snapshot for cost if provided (catalog pricing),
        # otherwise fall back to hardcoded prefix pricing.
        if price_snapshot is not None:
            cost = _cost_from_snapshot(price_snapshot, prompt_tokens, completion_tokens)
        else:
            cost = estimate_cost_usd(
                model,
                prompt_tokens,
                completion_tokens,
                cached_tokens=cached,
                cache_creation_tokens=creation,
            )
        # L8 PR-C (2026-09-09): 流式首字节延迟与总延迟——负值/None 视为未采样,
        # 字符串数字尽力 int() 转换 (兼容 LLMClient 偶发 str 字段)。
        # 落库时存 None 而不是 -1, 便于 SQL `WHERE first_token_ms IS NOT NULL` 过滤。
        def _norm_latency(value: Any) -> Optional[int]:
            if value is None:
                return None
            if isinstance(value, bool):  # bool 是 int 子类, 排除 True/False
                return None
            if isinstance(value, int):
                return value if value >= 0 else None
            if isinstance(value, str):
                try:
                    n = int(value)
                    return n if n >= 0 else None
                except (TypeError, ValueError):
                    return None
            return None

        ft = _norm_latency(first_token_ms)
        lt = _norm_latency(latency_ms)
        entry = UsageRecord(
            model=model,
            prompt_tokens=int(prompt_tokens),
            completion_tokens=int(completion_tokens),
            estimated_cost_usd=cost,
            # noqa UP017: datetime.UTC 需 py3.11+, timezone.utc 是 py3.8 兼容写法
            at=datetime.now(timezone.utc).isoformat(),  # noqa: UP017
            cached_tokens=cached,
            cache_read_tokens=read,
            cache_creation_tokens=creation,
            first_token_ms=ft,
            latency_ms=lt,
            endpoint_id=endpoint_id,
            price_snapshot=price_snapshot,
            context_breakdown=context_breakdown,
        )
        day = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            self._records.append(entry)
            _accumulate(
                self._totals,
                entry.prompt_tokens,
                entry.completion_tokens,
                cost,
                cached,
                read,
                creation,
            )
            model_bucket = self._by_model.setdefault(model, _empty_bucket())
            _accumulate(
                model_bucket,
                entry.prompt_tokens,
                entry.completion_tokens,
                cost,
                cached,
                read,
                creation,
            )
            day_bucket = self._daily.setdefault(day, _empty_bucket())
            _accumulate(
                day_bucket,
                entry.prompt_tokens,
                entry.completion_tokens,
                cost,
                cached,
                read,
                creation,
            )
        self._persist(entry, session_id)
        self._upsert_daily_rollup(entry, day)
        return entry

    @staticmethod
    def _persist(entry: UsageRecord, session_id: Optional[str]) -> None:
        """单行落库 (L8)。任何失败静默——用量是增强信息, 不是关键路径。"""
        try:
            import uuid

            from backend.data.database import _SQLITE_LOCK, get_database
            from backend.services.session_usage_accounting import accumulate_session_usage

            snapshot_json = None
            if entry.price_snapshot is not None:
                import json as _json
                snapshot_json = _json.dumps(entry.price_snapshot.to_dict(), ensure_ascii=False)
            breakdown_json = None
            if entry.context_breakdown is not None:
                import json as _json
                breakdown_json = _json.dumps(entry.context_breakdown, ensure_ascii=False)
            row = (
                str(uuid.uuid4()),
                session_id,
                entry.model,
                entry.prompt_tokens,
                entry.completion_tokens,
                entry.prompt_tokens + entry.completion_tokens,
                entry.estimated_cost_usd,
                int(time.time() * 1000),
                entry.cached_tokens,
                entry.cache_read_tokens,
                entry.cache_creation_tokens,
                entry.first_token_ms,
                entry.latency_ms,
                entry.endpoint_id,
                snapshot_json,
                # RT23 (round23): 编排子任务归因（ContextVar 自动携带）。
                current_task_id.get(),
                breakdown_json,
                # M4.3b: run 级归因（与 task_id 同时设置）。
                current_run_id.get(),
            )
            with _SQLITE_LOCK:
                get_database().get_connection().execute(
                    "INSERT INTO usage_events (id, session_id, model, prompt_tokens,"
                    " completion_tokens, total_tokens, estimated_cost_usd, created_at,"
                    " cached_tokens, cache_read_tokens, cache_creation_tokens,"
                    " first_token_ms, latency_ms, endpoint_id, price_snapshot, task_id,"
                    " context_breakdown, run_id)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    row,
                )
                get_database().get_connection().commit()
            accumulate_session_usage(session_id, entry.prompt_tokens + entry.completion_tokens, entry.estimated_cost_usd)
        except Exception as exc:  # noqa: BLE001 — fail-open 铁律
            logger.debug("usage_events 落库跳过: %s", exc)

    @staticmethod
    def _upsert_daily_rollup(entry: UsageRecord, day: str) -> None:
        """L8 PR-B (2026-09-09): 同步 upsert 当日 rollup 到 4 个 scope。

        scope 语义:
        - ``today``: 仅当天日期
        - ``7d``: 仅当天 (7d 视图按 day DESC 取 7 行由 routes 侧合并)
        - ``30d``: 仅当天 (同理)
        - ``total``: 仅当天 (total 视图 SUM 全表)

        每个 (day, scope, model) 一行, 每次 record() 增量 UPDATE。
        失败静默——用量是增强信息。

        Task 5 (2026-09-15): 增 ``known_requests`` / ``unknown_requests``
        计数器；cost 累加改为保留 null 语义 — 仅当本次 cost 非 null 才
        增加 estimated_cost_usd，避免把"未知成本"折合成 0。老库未迁移时
        SQL 会触发 no such column, 走 fallback SQL (不含新列) 兜底。
        """
        try:
            from backend.data.database import _SQLITE_LOCK, get_database

            now_ms = int(time.time() * 1000)
            cost = entry.estimated_cost_usd
            known_delta = 1 if cost is not None else 0
            unknown_delta = 0 if cost is not None else 1
            with _SQLITE_LOCK:
                conn = get_database().get_connection()
                for scope in ("today", "7d", "30d", "total"):
                    try:
                        conn.execute(
                            """
                            INSERT INTO usage_daily_rollups
                                (day, scope, model, requests, prompt_tokens,
                                 completion_tokens, cached_tokens,
                                 cache_read_tokens, cache_creation_tokens,
                                 estimated_cost_usd,
                                 known_requests, unknown_requests,
                                 updated_at)
                            VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(day, scope, model) DO UPDATE SET
                                requests = requests + 1,
                                prompt_tokens = prompt_tokens + excluded.prompt_tokens,
                                completion_tokens = completion_tokens + excluded.completion_tokens,
                                cached_tokens = cached_tokens + excluded.cached_tokens,
                                cache_read_tokens = cache_read_tokens + excluded.cache_read_tokens,
                                cache_creation_tokens = cache_creation_tokens + excluded.cache_creation_tokens,
                                estimated_cost_usd = CASE
                                    WHEN excluded.estimated_cost_usd IS NULL
                                        THEN usage_daily_rollups.estimated_cost_usd
                                    ELSE COALESCE(usage_daily_rollups.estimated_cost_usd, 0)
                                         + excluded.estimated_cost_usd
                                END,
                                known_requests = known_requests + excluded.known_requests,
                                unknown_requests = unknown_requests + excluded.unknown_requests,
                                updated_at = excluded.updated_at
                            """,
                            (
                                day,
                                scope,
                                entry.model,
                                entry.prompt_tokens,
                                entry.completion_tokens,
                                entry.cached_tokens,
                                entry.cache_read_tokens,
                                entry.cache_creation_tokens,
                                cost,
                                known_delta,
                                unknown_delta,
                                now_ms,
                            ),
                        )
                    except Exception as col_exc:  # noqa: BLE001
                        # 老库 rollup 表未迁移 (无 known/unknown 列) → 退回原 SQL
                        logger.debug(
                            "rollup upsert new-schema 失败, 回退旧 SQL: %s",
                            col_exc,
                        )
                        conn.execute(
                            """
                            INSERT INTO usage_daily_rollups
                                (day, scope, model, requests, prompt_tokens,
                                 completion_tokens, cached_tokens,
                                 cache_read_tokens, cache_creation_tokens,
                                 estimated_cost_usd, updated_at)
                            VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(day, scope, model) DO UPDATE SET
                                requests = requests + 1,
                                prompt_tokens = prompt_tokens + excluded.prompt_tokens,
                                completion_tokens = completion_tokens + excluded.completion_tokens,
                                cached_tokens = cached_tokens + excluded.cached_tokens,
                                cache_read_tokens = cache_read_tokens + excluded.cache_read_tokens,
                                cache_creation_tokens = cache_creation_tokens + excluded.cache_creation_tokens,
                                estimated_cost_usd = COALESCE(
                                    estimated_cost_usd, 0
                                ) + COALESCE(excluded.estimated_cost_usd, 0),
                                updated_at = excluded.updated_at
                            """,
                            (
                                day,
                                scope,
                                entry.model,
                                entry.prompt_tokens,
                                entry.completion_tokens,
                                entry.cached_tokens,
                                entry.cache_read_tokens,
                                entry.cache_creation_tokens,
                                cost,
                                now_ms,
                            ),
                        )
                conn.commit()
        except Exception as exc:  # noqa: BLE001
            logger.debug("daily_rollup upsert 失败: %s", exc)

    def session_usage_since(self, session_id: str, since_ms: int) -> int:
        """BU2 (round11): 自 since_ms 起，该会话累计 total_tokens。

        编排 run 级预算守门的数据面（run 首次派发时间戳为窗口起点；串行
        run 下等价于 run 用量）。DB 故障 fail-open 返 0 —— 预算是护栏，
        绝不因记账读取失败杀死派发链路。
        """
        try:
            from backend.data.database import _SQLITE_LOCK, get_database

            with _SQLITE_LOCK:
                row = get_database().get_connection().execute(
                    "SELECT COALESCE(SUM(total_tokens), 0) AS total"
                    " FROM usage_events WHERE session_id = ? AND created_at >= ?",
                    (session_id, int(since_ms)),
                ).fetchone()
            return int(row["total"] or 0) if row else 0
        except Exception as exc:  # noqa: BLE001 — fail-open（守门降级）
            logger.warning("session_usage_since 读取失败（预算守门降级）: %s", exc)
            return 0

    def task_usage_since(self, session_id: str, task_id: str, since_ms: int) -> int:
        """RT23 (round23): 指定任务的累计 total_tokens（task_id 归因查询）。

        依赖 usage_events.task_id 列（round23 schema migration）与
        _persist 中 ContextVar 携带的 task_id 归因。fail-open 返 0。
        """
        try:
            from backend.data.database import _SQLITE_LOCK, get_database

            with _SQLITE_LOCK:
                row = get_database().get_connection().execute(
                    "SELECT COALESCE(SUM(total_tokens), 0) AS total"
                    " FROM usage_events WHERE session_id = ? AND task_id = ?"
                    " AND created_at >= ?",
                    (session_id, task_id, int(since_ms)),
                ).fetchone()
            return int(row["total"] or 0) if row else 0
        except Exception as exc:  # noqa: BLE001 — fail-open
            logger.warning("task_usage_since 读取失败: %s", exc)
            return 0

    def last_request(self, session_id: str) -> Optional[Dict[str, Any]]:
        """U17: 该会话最近一次**主链路** LLM 请求的用量行。

        上一轮请求的 ``prompt_tokens`` 是"当前上下文占用"的最佳可得代理:
        本轮请求 = 历史 + system + 新消息, 恰为下一轮开始前的上下文基线。
        ``task_id IS NULL`` 过滤编排子任务行——子代理的上下文构成与主
        会话不同,混入会让 ContextMeter 显示成子代理的占用。
        DB 不可用 / 无记录 → None (前端隐藏指示器)。
        """
        try:
            from backend.data.database import _SQLITE_LOCK, get_database

            with _SQLITE_LOCK:
                row = get_database().get_connection().execute(
                    "SELECT model, prompt_tokens, cached_tokens, created_at,"
                    " context_breakdown"
                    " FROM usage_events WHERE session_id = ? AND task_id IS NULL"
                    " ORDER BY created_at DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
        except Exception as exc:  # noqa: BLE001
            logger.debug("last_request 读取失败: %s", exc)
            return None
        if row is None:
            return None
        breakdown = None
        if row["context_breakdown"]:
            try:
                import json as _json

                breakdown = _json.loads(row["context_breakdown"])
            except (ValueError, TypeError):
                breakdown = None
        return {
            "model": str(row["model"] or ""),
            "prompt_tokens": int(row["prompt_tokens"] or 0),
            "cached_tokens": int(row["cached_tokens"] or 0),
            "at_ms": int(row["created_at"] or 0),
            "context_breakdown": breakdown,
        }

    def prompt_cache_attribution(self, session_id: str) -> Dict[str, Any]:
        """P2: 最近两次主链路请求的 prompt cache 破坏归因（content-free）。

        只读 usage_events 数值列与 compaction_events 时间戳；DB 不可用或
        样本不足时返回 ``{"kind": "no_data"/"unavailable"}``，绝不抛错。
        """
        try:
            import os

            from backend.chat.prompt_cache_attribution import (
                DEFAULT_TTL_SECONDS,
                CacheSample,
                attribute_cache_break,
            )
            from backend.data.database import _SQLITE_LOCK, get_database

            with _SQLITE_LOCK:
                conn = get_database().get_connection()
                rows = conn.execute(
                    "SELECT model, endpoint_id, prompt_tokens, cached_tokens,"
                    " cache_read_tokens, created_at"
                    " FROM usage_events WHERE session_id = ? AND task_id IS NULL"
                    " ORDER BY created_at DESC LIMIT 2",
                    (session_id,),
                ).fetchall()
                if len(rows) < 2:
                    return {"kind": "no_data"}
                curr, prev = rows[0], rows[1]
                # P2-G：端点/模型切换即缓存域切换，不做 TTL/压缩归因。
                prev_model = str(prev["model"] or "")
                curr_model = str(curr["model"] or "")
                prev_endpoint = str(prev["endpoint_id"] or "")
                curr_endpoint = str(curr["endpoint_id"] or "")
                if prev_model != curr_model or prev_endpoint != curr_endpoint:
                    return {
                        "kind": "route_changed",
                        "previous_model": prev["model"],
                        "current_model": curr["model"],
                        "previous_endpoint_id": prev["endpoint_id"],
                        "current_endpoint_id": curr["endpoint_id"],
                    }
                compaction_between = bool(
                    conn.execute(
                        "SELECT 1 FROM compaction_events WHERE session_id = ?"
                        " AND created_at > ? AND created_at <= ? LIMIT 1",
                        (
                            session_id,
                            int(prev["created_at"] or 0),
                            int(curr["created_at"] or 0),
                        ),
                    ).fetchone()
                )
            raw_ttl = os.environ.get("SAGE_PROMPT_CACHE_TTL_SECONDS", "").strip()
            ttl_seconds = (
                int(raw_ttl)
                if raw_ttl.isdigit() and int(raw_ttl) > 0
                else DEFAULT_TTL_SECONDS
            )
            # P1-7: 前缀漂移信号 —— 只认**落在这两次采样之间**的漂移观测。
            # 漂移追踪器按观测时刻留痕（带时间戳的有界队列），因此可以把
            # "最近一次观测"这种全局近似收紧到 (prev, curr] 窗口：窗口外
            # 更早的漂移不解释本轮缓存断，窗口内的新漂移才是候选解释。
            # 归因顺序里 prefix_drift 排在 history_rewrite 之后、unknown 之前，
            # 即使命中也不会盖掉更强的解释。
            prefix_drifted = False
            try:
                from backend.chat.prefix_stability import prefix_stability_tracker

                prefix_drifted = prefix_stability_tracker().drifted_between(
                    session_id,
                    int(prev["created_at"] or 0),
                    int(curr["created_at"] or 0),
                )
            except Exception as drift_err:  # noqa: BLE001 — 归因降级为不含漂移
                logger.debug("prefix drift 状态读取失败: %s", drift_err)
            return attribute_cache_break(
                CacheSample(
                    prompt_tokens=int(prev["prompt_tokens"] or 0),
                    cache_read_tokens=int(prev["cache_read_tokens"] or 0),
                    cached_tokens=int(prev["cached_tokens"] or 0),
                    created_at_ms=int(prev["created_at"] or 0),
                ),
                CacheSample(
                    prompt_tokens=int(curr["prompt_tokens"] or 0),
                    cache_read_tokens=int(curr["cache_read_tokens"] or 0),
                    cached_tokens=int(curr["cached_tokens"] or 0),
                    created_at_ms=int(curr["created_at"] or 0),
                ),
                compaction_between=compaction_between,
                prefix_drifted=prefix_drifted,
                ttl_seconds=ttl_seconds,
            )
        except Exception as exc:  # noqa: BLE001 — 归因失败不影响用量响应
            logger.debug("prompt cache attribution 读取失败: %s", exc)
            return {"kind": "unavailable"}

    def cache_warm_observation(
        self, session_id: str, limit: int = 500
    ) -> Dict[str, Any]:
        """P2-E：cache warmer 观测 —— TTL 过期导致的重编码机会（content-free）。

        纯读侧统计（写路径零改动）：最近 ``limit`` 条主链路 usage 的相邻
        对里，量化"上一请求确证命中缓存、本轮因 TTL 过期未命中"的次数与
        本可命中的 token（口径见 ``backend.chat.cache_warm_observation``）。
        DB 不可用时返回零值骨架，绝不抛错。
        """
        from backend.chat.cache_warm_observation import (
            summarize_warm_opportunities,
        )
        from backend.chat.prompt_cache_attribution import resolve_cache_ttl_seconds

        ttl_seconds = resolve_cache_ttl_seconds()
        try:
            from backend.data.database import _SQLITE_LOCK, get_database

            with _SQLITE_LOCK:
                conn = get_database().get_connection()
                rows = conn.execute(
                    "SELECT model, endpoint_id, prompt_tokens, cached_tokens,"
                    " cache_read_tokens, created_at FROM usage_events"
                    " WHERE session_id = ? AND task_id IS NULL"
                    " ORDER BY created_at DESC LIMIT ?",
                    (session_id, max(1, int(limit))),
                ).fetchall()
                samples = [
                    {
                        "model": row["model"],
                        "endpoint_id": row["endpoint_id"],
                        "prompt_tokens": row["prompt_tokens"],
                        "cached_tokens": row["cached_tokens"],
                        "cache_read_tokens": row["cache_read_tokens"],
                        "created_at_ms": row["created_at"],
                    }
                    for row in reversed(rows)
                ]
                compaction_times = []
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
            return summarize_warm_opportunities(
                samples, compaction_times, ttl_seconds
            )
        except Exception as exc:  # noqa: BLE001 — 观测失败不影响用量响应
            logger.debug("cache warm observation 读取失败: %s", exc)
            return summarize_warm_opportunities([], [], ttl_seconds)

    def session_summary(self, session_id: str) -> Dict[str, Any]:
        """U14: 某会话的持久化用量聚合 (DB 直查, 重启不丢)。

        U17: 追加 ``last_*`` 字段——该会话最近一次请求的模型与 prompt
        用量 (ContextMeter 数据源); 无记录时为 None。

        L8 PR-A (2026-09-09): 补 ``cache_read_tokens`` /
        ``cache_creation_tokens`` 列聚合，并派生 ``cache_hit_rate`` —
        cache_read 在所有可缓存 token 中的占比，反映 prompt cache 利用率。

        2026-10-28 (performance-stats): 追加延迟统计 —— avg/p95/max latency_ms。
        """
        try:
            from backend.data.database import _SQLITE_LOCK, get_database

            with _SQLITE_LOCK:
                conn = get_database().get_connection()
                row = conn.execute(
                    "SELECT COUNT(*) AS requests,"
                    " COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,"
                    " COALESCE(SUM(completion_tokens), 0) AS completion_tokens,"
                    " COALESCE(SUM(total_tokens), 0) AS total_tokens,"
                    " COALESCE(SUM(cached_tokens), 0) AS cached_tokens,"
                    " COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,"
                    " COALESCE(SUM(cache_creation_tokens), 0) AS cache_creation_tokens,"
                    " COALESCE(SUM(estimated_cost_usd), 0) AS estimated_cost_usd"
                    " FROM usage_events WHERE session_id = ?",
                    (session_id,),
                ).fetchone()

                # 2026-10-28: 延迟统计（avg/p95/max）
                latency_rows = conn.execute(
                    "SELECT latency_ms FROM usage_events "
                    "WHERE session_id = ? AND latency_ms IS NOT NULL "
                    "ORDER BY latency_ms ASC",
                    (session_id,),
                ).fetchall()

                # 2026-10-28: 按模型分组的平均延迟
                model_latency_rows = conn.execute(
                    "SELECT model, AVG(latency_ms) as avg_latency_ms, COUNT(*) as count"
                    " FROM usage_events "
                    "WHERE session_id = ? AND latency_ms IS NOT NULL "
                    "GROUP BY model "
                    "ORDER BY count DESC",
                    (session_id,),
                ).fetchall()
        except Exception as exc:  # noqa: BLE001
            logger.debug("session_summary 读取失败: %s", exc)
            summary = {
                "session_id": session_id,
                "requests": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "cached_tokens": 0,
                "cache_read_tokens": 0,
                "cache_creation_tokens": 0,
                "estimated_cost_usd": 0.0,
            }
            last = None
            latency_stats = {"avg_latency_ms": None, "p95_latency_ms": None, "max_latency_ms": None}
            model_latency_stats = []
        else:
            cache_read = int(row["cache_read_tokens"]) if row else 0
            cache_creation = int(row["cache_creation_tokens"]) if row else 0
            cached_total = int(row["cached_tokens"]) if row else 0
            prompt_total = int(row["prompt_tokens"]) if row else 0
            # 派生: 命中占可缓存输入的比例 (回退旧口径 cached_tokens 兼容老库)
            eligible = prompt_total + cache_creation  # 旧库 cache_creation=0 → 等于 prompt
            hit_rate = round(cache_read / eligible, 6) if eligible > 0 else 0.0
            if cache_read == 0 and cache_creation == 0 and cached_total > 0:
                # 旧库 (PR-A 迁移前写入的记录) 全部 cached_tokens 视为 cache_read
                hit_rate = (
                    round(cached_total / prompt_total, 6) if prompt_total > 0 else 0.0
                )
            summary = {
                "session_id": session_id,
                "requests": int(row["requests"]) if row else 0,
                "prompt_tokens": prompt_total,
                "completion_tokens": int(row["completion_tokens"]) if row else 0,
                "total_tokens": int(row["total_tokens"]) if row else 0,
                "cached_tokens": cached_total,
                "cache_read_tokens": cache_read,
                "cache_creation_tokens": cache_creation,
                "cache_hit_rate": hit_rate,
                "estimated_cost_usd": float(row["estimated_cost_usd"]) if row else 0.0,
            }
            last = self.last_request(session_id)

            # 2026-10-28: 计算延迟统计（avg/p95/max）
            if latency_rows:
                latencies = [int(r["latency_ms"]) for r in latency_rows]
                n = len(latencies)
                avg_latency = sum(latencies) / n
                # P95: 第95百分位（向上取整索引）
                p95_index = min(int(n * 0.95), n - 1)
                p95_latency = latencies[p95_index]
                max_latency = latencies[-1]
                latency_stats = {
                    "avg_latency_ms": int(avg_latency),
                    "p95_latency_ms": p95_latency,
                    "max_latency_ms": max_latency,
                }
            else:
                latency_stats = {"avg_latency_ms": None, "p95_latency_ms": None, "max_latency_ms": None}

            # 2026-10-28: 按模型分组的平均延迟
            if model_latency_rows:
                model_latency_stats = [
                    {
                        "model": r["model"],
                        "avg_latency_ms": int(r["avg_latency_ms"]),
                        "count": int(r["count"]),
                    }
                    for r in model_latency_rows
                ]
            else:
                model_latency_stats = []
        # Task 5: resolve effective context window for the last used model.
        # 复用 context_window 服务的完整解析级联——尊重用户的 autoContext 开关与
        # 手动 maxContext 钉值;此前此处硬写 automatic=True,手动模式用户的
        # 百分比按 catalog 窗口算,与请求实际使用的预算不一致。
        eff_window = None
        if last and last.get("model"):
            try:
                from backend.data.settings_canonicalizer import to_camel
                from backend.data.settings_repo import SettingsRepository
                from backend.services.context_window import resolve_effective_window

                raw = SettingsRepository().get_json("app_settings")
                settings = to_camel(raw) if isinstance(raw, dict) else {}
                eff_window = resolve_effective_window(
                    model_id=last["model"],
                    max_context=settings.get("maxContext"),
                    auto_context=settings.get("autoContext"),
                )
            except Exception:
                pass  # fail-open: catalog/settings unavailable

        summary.update(
            {
                "last_model": last["model"] if last else None,
                "last_prompt_tokens": last["prompt_tokens"] if last else None,
                "last_cached_tokens": last["cached_tokens"] if last else None,
                "last_at_ms": last["at_ms"] if last else None,
                "last_context_breakdown": (last or {}).get("context_breakdown"),
                "effective_context_window": eff_window,
                # 2026-10-28: 延迟统计
                "avg_latency_ms": latency_stats["avg_latency_ms"],
                "p95_latency_ms": latency_stats["p95_latency_ms"],
                "max_latency_ms": latency_stats["max_latency_ms"],
                "latency_by_model": model_latency_stats,
                "cache_attribution": self.prompt_cache_attribution(session_id),
                "cache_warm_observation": self.cache_warm_observation(session_id),
                # P4-T2: 会话级缓存浪费账本（pi cache-stats，content-free）
                "cache_waste": load_session_cache_waste(session_id),
            }
        )
        return summary

    def today_cost_usd(self) -> float:
        """F5: 今日已花费的持久化估算 (本地日界)。DB 不可用 → 0 (限额失效)。"""
        try:
            from backend.data.database import _SQLITE_LOCK, get_database

            day_start = datetime.strptime(datetime.now().strftime("%Y-%m-%d"), "%Y-%m-%d")  # noqa: DTZ007 — 本地日界, 非时区敏感
            start_ms = int(day_start.timestamp() * 1000)
            with _SQLITE_LOCK:
                row = get_database().get_connection().execute(
                    "SELECT COALESCE(SUM(estimated_cost_usd), 0) AS total"
                    " FROM usage_events WHERE created_at >= ?",
                    (start_ms,),
                ).fetchone()
            return float(row["total"]) if row else 0.0
        except Exception as exc:  # noqa: BLE001
            logger.debug("today_cost_usd 读取失败: %s", exc)
            return 0.0

    def summary(self) -> Dict[str, Any]:
        """返回 {totals, by_model, today, cache_hit_rate} 快照。

        L8 PR-A (2026-09-09): 派生 ``cache_hit_rate`` = cache_read /
        (prompt + cache_creation)。为 0 时返回 0.0 (避免除零)。
        Task 5 (2026-09-15): 追加 ``known_requests`` / ``unknown_requests``
        / ``has_partial_estimates`` 聚合，用于前端标记部分估算。
        """
        day = datetime.now().strftime("%Y-%m-%d")
        with self._lock:
            totals_snapshot = dict(self._totals)
            by_model = [
                {"model": model, **bucket}
                for model, bucket in sorted(
                    self._by_model.items(),
                    key=lambda kv: kv[1]["requests"],
                    reverse=True,
                )
            ]
            today_snapshot = dict(self._daily.get(day, _empty_bucket()))
        cache_read = int(totals_snapshot.get("cache_read_tokens") or 0)
        cache_creation = int(totals_snapshot.get("cache_creation_tokens") or 0)
        prompt_total = int(totals_snapshot.get("prompt_tokens") or 0)
        eligible = prompt_total + cache_creation
        hit_rate = round(cache_read / eligible, 6) if eligible > 0 else 0.0
        if cache_read == 0 and cache_creation == 0:
            # 兼容: 旧调用只填 cached_tokens 时, 把 cached_tokens 当作 cache_read
            cached_legacy = int(totals_snapshot.get("cached_tokens") or 0)
            if cached_legacy and prompt_total:
                hit_rate = round(cached_legacy / prompt_total, 6)
        # Task 5: known/unknown 聚合 (内存态覆盖 totals + today 两个 bucket)
        known_total = int(totals_snapshot.get("known_requests") or 0)
        unknown_total = int(totals_snapshot.get("unknown_requests") or 0)
        known_today = int(today_snapshot.get("known_requests") or 0)
        unknown_today = int(today_snapshot.get("unknown_requests") or 0)
        return {
            "totals": totals_snapshot,
            "by_model": by_model,
            "today": today_snapshot,
            "cache_hit_rate": hit_rate,
            "known_requests": known_total,
            "unknown_requests": unknown_total,
            "has_partial_estimates": known_total > 0 and unknown_total > 0,
            "known_requests_today": known_today,
            "unknown_requests_today": unknown_today,
        }

    @staticmethod
    def _local_day_start_ms() -> int:
        """当天本地 00:00 的 epoch 毫秒 (today 视图边界)。"""
        day_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        return int(day_start.timestamp() * 1000)

    def _aggregate_events_since(
        self, start_ms: int
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        """从 usage_events 聚合 start_ms 之后的用量 (today 视图的持久数据源)。

        与内存态 ``summary()`` 返回同构的 (totals, by_model)。DB 异常向上抛，
        由调用方决定是否降级到内存态。成本按 null 语义保留：范围内全为
        未知定价时 ``estimated_cost_usd`` 保持 None 而非 0。
        """
        from backend.data.database import _SQLITE_LOCK, get_database

        with _SQLITE_LOCK:
            rows = get_database().get_connection().execute(
                "SELECT model,"
                " COUNT(*) AS requests,"
                " COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,"
                " COALESCE(SUM(completion_tokens), 0) AS completion_tokens,"
                " COALESCE(SUM(cached_tokens), 0) AS cached_tokens,"
                " COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,"
                " COALESCE(SUM(cache_creation_tokens), 0) AS cache_creation_tokens,"
                " SUM(CASE WHEN estimated_cost_usd IS NULL THEN 0 ELSE 1 END)"
                " AS known_requests,"
                " SUM(CASE WHEN estimated_cost_usd IS NULL THEN 1 ELSE 0 END)"
                " AS unknown_requests,"
                " SUM(estimated_cost_usd) AS estimated_cost_usd"
                " FROM usage_events WHERE created_at >= ?"
                " GROUP BY model ORDER BY requests DESC, prompt_tokens DESC, model ASC",
                (int(start_ms),),
            ).fetchall()
        agg = _empty_bucket()
        agg["known_requests"] = 0
        agg["unknown_requests"] = 0
        by_model: List[Dict[str, Any]] = []
        for row in rows:
            cost = row["estimated_cost_usd"]
            bucket = {
                "model": str(row["model"] or ""),
                "requests": int(row["requests"] or 0),
                "prompt_tokens": int(row["prompt_tokens"] or 0),
                "completion_tokens": int(row["completion_tokens"] or 0),
                "cached_tokens": int(row["cached_tokens"] or 0),
                "cache_read_tokens": int(row["cache_read_tokens"] or 0),
                "cache_creation_tokens": int(row["cache_creation_tokens"] or 0),
                "estimated_cost_usd": None if cost is None else float(cost),
                "known_requests": int(row["known_requests"] or 0),
                "unknown_requests": int(row["unknown_requests"] or 0),
            }
            by_model.append(bucket)
            agg["requests"] += bucket["requests"]
            agg["prompt_tokens"] += bucket["prompt_tokens"]
            agg["completion_tokens"] += bucket["completion_tokens"]
            agg["cached_tokens"] += bucket["cached_tokens"]
            agg["cache_read_tokens"] += bucket["cache_read_tokens"]
            agg["cache_creation_tokens"] += bucket["cache_creation_tokens"]
            agg["known_requests"] += bucket["known_requests"]
            agg["unknown_requests"] += bucket["unknown_requests"]
            if cost is not None:
                agg["estimated_cost_usd"] = round(
                    float(agg["estimated_cost_usd"] or 0.0) + float(cost), 8
                )
        return agg, by_model

    def summary_with_range(self, range_: str) -> Dict[str, Any]:
        """L8 PR-B (2026-09-09): 按时间范围返回 summary。

        ``range_`` 取值:
        - ``today``: 从 usage_events 聚合本地当日记录（重启不丢）
        - ``7d`` / ``30d``: 从 usage_daily_rollups 取最近 N 天 SUM 聚合
        - ``total``: 从 usage_daily_rollups 全表 SUM 聚合

        DB 异常时降级返回内存态 summary — 避免面板白屏。

        Task 5 (2026-09-15): 追加 ``known_requests`` / ``unknown_requests``
        / ``has_partial_estimates`` — 让前端能标出"部分估算"。所有 range
        都从 rollup 聚合或 usage_events 直接产出这三个字段，不再有路径差异。
        """
        if range_ == "today":
            try:
                agg, by_model = self._aggregate_events_since(self._local_day_start_ms())
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "summary_with_range(today) DB 异常, 降级到内存态: %s", exc
                )
                data = dict(self.summary())
                data["range"] = "today"
                return data
            prompt_total = int(agg["prompt_tokens"] or 0)
            cache_read = int(agg["cache_read_tokens"] or 0)
            cache_creation = int(agg["cache_creation_tokens"] or 0)
            eligible = prompt_total + cache_creation
            hit_rate = round(cache_read / eligible, 6) if eligible > 0 else 0.0
            if cache_read == 0 and cache_creation == 0:
                # 兼容: 旧记录只有 cached_tokens 时按 cache_read 口径处理
                cached_legacy = int(agg["cached_tokens"] or 0)
                if cached_legacy and prompt_total:
                    hit_rate = round(cached_legacy / prompt_total, 6)
            known_total = int(agg["known_requests"] or 0)
            unknown_total = int(agg["unknown_requests"] or 0)
            return {
                "totals": agg,
                "by_model": by_model,
                "today": dict(agg),
                "cache_hit_rate": hit_rate,
                "range": "today",
                "known_requests": known_total,
                "unknown_requests": unknown_total,
                "has_partial_estimates": known_total > 0 and unknown_total > 0,
                "known_requests_today": known_total,
                "unknown_requests_today": unknown_total,
            }
        try:
            days = {"7d": 7, "30d": 30}.get(range_)
            from backend.data.database import _SQLITE_LOCK, get_database

            with _SQLITE_LOCK:
                conn = get_database().get_connection()
                if days is not None:
                    # 取最近 N 天: 按 day DESC 拿 N 行后 SUM
                    rows = conn.execute(
                        "SELECT * FROM usage_daily_rollups"
                        " WHERE scope = ? ORDER BY day DESC LIMIT ?",
                        (range_, days),
                    ).fetchall()
                else:
                    # total: 全表 SUM
                    rows = conn.execute(
                        "SELECT * FROM usage_daily_rollups WHERE scope = ?",
                        (range_,),
                    ).fetchall()
            agg = _empty_bucket()
            agg["known_requests"] = 0
            agg["unknown_requests"] = 0
            by_model: Dict[str, Dict[str, Any]] = {}
            cache_read = 0
            cache_creation = 0
            # Task 5: preserve null cost semantics — if all rows have null
            # cost, aggregated estimated_cost_usd stays None (not 0.0).
            # Rollup rows store null when the underlying request had unknown
            # cost; summing null as 0 would silently invent pricing.
            any_cost_known = False
            for row in rows:
                agg["requests"] += int(row["requests"] or 0)
                agg["prompt_tokens"] += int(row["prompt_tokens"] or 0)
                agg["completion_tokens"] += int(row["completion_tokens"] or 0)
                agg["cached_tokens"] += int(row["cached_tokens"] or 0)
                cache_read += int(row["cache_read_tokens"] or 0)
                cache_creation += int(row["cache_creation_tokens"] or 0)
                cost = row["estimated_cost_usd"]
                if cost is not None:
                    current = agg["estimated_cost_usd"]
                    agg["estimated_cost_usd"] = (
                        float(current or 0) + float(cost)
                    )
                    any_cost_known = True
                # Task 5: rollup 表带 known/unknown 列 (迁移后), 兼容老库无列
                # 时回退 0 — 此时 has_partial_estimates 会 false, 安全降级。
                agg["known_requests"] += int(row["known_requests"] or 0)
                agg["unknown_requests"] += int(row["unknown_requests"] or 0)
                model = str(row["model"] or "")
                bucket = by_model.setdefault(model, _empty_bucket())
                bucket["requests"] += int(row["requests"] or 0)
                bucket["prompt_tokens"] += int(row["prompt_tokens"] or 0)
                bucket["completion_tokens"] += int(row["completion_tokens"] or 0)
                bucket["cached_tokens"] += int(row["cached_tokens"] or 0)
                bucket["cache_read_tokens"] = (
                    int(bucket.get("cache_read_tokens") or 0)
                    + int(row["cache_read_tokens"] or 0)
                )
                bucket["cache_creation_tokens"] = (
                    int(bucket.get("cache_creation_tokens") or 0)
                    + int(row["cache_creation_tokens"] or 0)
                )
                bucket["known_requests"] = (
                    int(bucket.get("known_requests") or 0)
                    + int(row["known_requests"] or 0)
                )
                bucket["unknown_requests"] = (
                    int(bucket.get("unknown_requests") or 0)
                    + int(row["unknown_requests"] or 0)
                )
                if cost is not None:
                    bucket_current = bucket["estimated_cost_usd"]
                    bucket["estimated_cost_usd"] = (
                        float(bucket_current or 0) + float(cost)
                    )
            # If no rollup row had a non-null cost, force aggregate back to None
            # (_empty_bucket default is None; only flip to 0.0 happened above)
            if not any_cost_known:
                agg["estimated_cost_usd"] = None
            prompt_total = agg["prompt_tokens"]
            eligible = prompt_total + cache_creation
            hit_rate = round(cache_read / eligible, 6) if eligible > 0 else 0.0
            known_total = int(agg["known_requests"] or 0)
            unknown_total = int(agg["unknown_requests"] or 0)
            return {
                "totals": agg,
                "by_model": [
                    {"model": m, **b}
                    for m, b in sorted(
                        by_model.items(),
                        key=lambda kv: kv[1]["requests"],
                        reverse=True,
                    )
                ],
                # 7d/30d/total 没有 today 字段, 用 totals 填占位, 前端按 range 渲染
                "today": agg if range_ == "today" else _empty_bucket(),
                "cache_hit_rate": hit_rate,
                "range": range_,
                "known_requests": known_total,
                "unknown_requests": unknown_total,
                "has_partial_estimates": known_total > 0 and unknown_total > 0,
            }
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "summary_with_range(%s) DB 异常, 降级到内存态: %s", range_, exc
            )
            data = dict(self.summary())
            data["range"] = range_
            return data

    def recent(self, limit: int = 50) -> List[UsageRecord]:
        """返回最近 ``limit`` 条记录 (新 → 旧)。"""
        with self._lock:
            items = list(self._records)
        items.reverse()
        return items[:limit]

    def reset(self) -> None:
        """清空全部状态 (测试用)。"""
        with self._lock:
            self._records.clear()
            self._by_model.clear()
            self._daily.clear()
            self._totals = _empty_bucket()


# 模块级单例: LLMClient 写入, /api/v1/usage 读取。
usage_tracker = UsageTracker()
