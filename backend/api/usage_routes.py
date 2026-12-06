"""Usage/cost summary routes (M6 生态扩展)。

GET /api/v1/usage → {totals, by_model, today, cache_hit_rate}。
数据源是模块级内存 tracker (backend.services.usage_tracker.usage_tracker)。

GET /api/v1/usage/session/{session_id} → 该会话的持久化用量聚合
(L8, 批次 C): 来自 usage_events 表, 重启不丢。

GET /api/v1/usage/requests → 按时间倒序分页列出 usage_events 行
(L8 PR-B, 2026-09-09), 用作请求详情面板。

GET /api/v1/usage/trend → 按时间桶聚合的请求/Token/成本/命中率序列
(L8 PR-C, 2026-09-09), 用作趋势图。

GET /api/v1/usage/export.csv → CSV 导出 usage_events 行
(L8 PR-C, 2026-09-09), range 过滤 + session_id 可选。

L8 PR-A (2026-09-09): summary 增 cache_hit_rate 派生指标;
session_summary 增 cache_read / cache_creation 拆分列与派生命中率。
L8 PR-B (2026-09-09): range 扩到 (today|7d|30d|total); 加 /requests 分页端点。
L8 PR-C (2026-09-09): 加 /trend 时序 + /export.csv 导出; first_token_ms /
latency_ms 落库与透出。
"""

from __future__ import annotations

import csv
import io
import logging
import time
from datetime import datetime, timedelta, timezone  # datetime.UTC 是 Py 3.11+, sage-backend 跑 3.10
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse

from backend.services.usage_tracker import usage_tracker
from backend.utils.timezones import local_now

router = APIRouter(prefix="/usage", tags=["usage"])
logger = logging.getLogger(__name__)


@router.get("")
async def get_usage_summary(
    range: str = Query(  # noqa: A002 — 与 OpenAPI schema 字段名一致
        "today", pattern="^(today|7d|30d|total)$"
    ),
) -> Dict[str, Any]:
    """返回累计用量、按模型聚合、当日用量与缓存命中率。

    L8 PR-B: range 扩到 today/7d/30d/total; 7d/30d/total 走
    usage_daily_rollups 预聚合 (失败降级回内存态)。
    """
    return usage_tracker.summary_with_range(range)


@router.get("/requests")
async def list_usage_requests(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session_id: Optional[str] = Query(None),
) -> Dict[str, Any]:
    """L8 PR-B (2026-09-09): 按 created_at DESC 分页列出 usage_events 行。

    - ``limit``: 1~500, 默认 50
    - ``offset``: ≥0
    - ``session_id``: 可选过滤

    返回 ``{items: [...], total: int, limit, offset}``。
    """
    try:
        from backend.data.database import _SQLITE_LOCK, get_database

        with _SQLITE_LOCK:
            conn = get_database().get_connection()
            where = ""
            params: tuple = ()
            if session_id is not None:
                where = " WHERE session_id = ?"
                params = (session_id,)
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM usage_events{where}", params
            ).fetchone()
            total = int(total_row["cnt"]) if total_row else 0
            rows = conn.execute(
                f"SELECT id, session_id, model, prompt_tokens, completion_tokens,"
                f" total_tokens, cached_tokens, cache_read_tokens,"
                f" cache_creation_tokens, estimated_cost_usd, created_at,"
                f" endpoint_id, price_snapshot"
                f" FROM usage_events{where}"
                f" ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        items: List[Dict[str, Any]] = []
        for row in rows:
            created_at = int(row["created_at"] or 0)
            cost = row["estimated_cost_usd"]
            has_snapshot = row["price_snapshot"] is not None
            items.append(
                {
                    "id": str(row["id"] or ""),
                    "session_id": row["session_id"],
                    "model": str(row["model"] or ""),
                    "prompt_tokens": int(row["prompt_tokens"] or 0),
                    "completion_tokens": int(row["completion_tokens"] or 0),
                    "total_tokens": int(row["total_tokens"] or 0),
                    "cached_tokens": int(row["cached_tokens"] or 0),
                    "cache_read_tokens": int(row["cache_read_tokens"] or 0),
                    "cache_creation_tokens": int(row["cache_creation_tokens"] or 0),
                    "estimated_cost_usd": cost,
                    "known_cost": cost is not None,
                    "endpoint_id": row["endpoint_id"],
                    "has_price_snapshot": has_snapshot,
                    "created_at_ms": created_at,
                    "created_at_iso": _iso_from_ms(created_at),
                }
            )
        return {"items": items, "total": total, "limit": limit, "offset": offset}
    except Exception as exc:  # noqa: BLE001
        return {"items": [], "total": 0, "limit": limit, "offset": offset, "error": str(exc)}


def _iso_from_ms(ms: int) -> str:
    if ms <= 0:
        return ""
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ms / 1000.0))
    except Exception:  # noqa: BLE001
        return ""


@router.get("/by-endpoint")
async def get_usage_by_endpoint() -> Dict[str, Any]:
    """P0-B (2026-09-18): 按 endpoint_id 聚合今日/本月用量 (端点限额面板)。

    - ``today_*``: UTC 当日 0 点起
    - ``month_*``: UTC 当月 1 号 0 点起
    - ``month_cost_usd`` 保持 null 语义 (整月无已知成本 → None, 不折 0)
    - ``endpoint_id`` 为 null 的行原样透出, 前端归入"未归属端点"
    """
    try:
        from backend.data.database import _SQLITE_LOCK, get_database

        now = datetime.now(timezone.utc)  # noqa: UP017 — datetime.UTC 是 Py 3.11+，main 跑 3.10
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = day_start.replace(day=1)
        day_ms = int(day_start.timestamp() * 1000)
        month_ms = int(month_start.timestamp() * 1000)
        with _SQLITE_LOCK:
            conn = get_database().get_connection()
            rows = conn.execute(
                "SELECT endpoint_id,"
                " COUNT(*) AS total_requests,"
                " COALESCE(SUM(total_tokens), 0) AS total_tokens,"
                " SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END) AS today_requests,"
                " COALESCE(SUM(CASE WHEN created_at >= ? THEN total_tokens ELSE 0 END), 0)"
                " AS today_tokens,"
                " SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END) AS month_requests,"
                " COALESCE(SUM(CASE WHEN created_at >= ? THEN total_tokens ELSE 0 END), 0)"
                " AS month_tokens,"
                " SUM(CASE WHEN created_at >= ? THEN estimated_cost_usd ELSE NULL END)"
                " AS month_cost"
                " FROM usage_events GROUP BY endpoint_id ORDER BY total_tokens DESC",
                (day_ms, day_ms, month_ms, month_ms, month_ms),
            ).fetchall()
        items = [
            {
                "endpoint_id": row["endpoint_id"],
                "total_requests": int(row["total_requests"] or 0),
                "total_tokens": int(row["total_tokens"] or 0),
                "today_requests": int(row["today_requests"] or 0),
                "today_tokens": int(row["today_tokens"] or 0),
                "month_requests": int(row["month_requests"] or 0),
                "month_tokens": int(row["month_tokens"] or 0),
                "month_cost_usd": (
                    None if row["month_cost"] is None else round(float(row["month_cost"]), 6)
                ),
            }
            for row in rows
        ]
        return {
            "items": items,
            "day_start_utc": day_start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "month_start_utc": month_start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    except Exception as exc:  # noqa: BLE001
        return {"items": [], "error": str(exc)}


@router.get("/session/{session_id}")
async def get_session_usage(session_id: str) -> Dict[str, Any]:
    """返回某会话的持久化用量聚合 (U14 头部徽章数据源)。

    L8 PR-A: 含 cache_read_tokens / cache_creation_tokens / cache_hit_rate。
    P0 (2026-12-06): 追加 ``compaction_stats`` —— 本会话全生命周期的压缩遥测
    （content-free；表未迁移或读取失败时由 get_compaction_stats 返回空骨架）。
    """
    summary = usage_tracker.session_summary(session_id)
    if isinstance(summary, dict):
        try:
            from backend.chat.compaction_events import get_compaction_stats

            summary["compaction_stats"] = get_compaction_stats(
                session_id=session_id, days=0
            )
        except Exception as exc:  # noqa: BLE001 — 遥测读取失败不得影响用量响应
            logger.debug("compaction_stats 注入失败(忽略): %s", exc)
    return summary


# ==================== L8 PR-C (2026-09-09): trend + CSV export ====================


_RANGE_TO_BUCKET = {
    "today": "hour",
    "7d": "day",
    "30d": "day",
    "total": "day",
}
_RANGE_TO_DAYS = {
    "today": 1,
    "7d": 7,
    "30d": 30,
    "total": 90,  # 截断 total 到 90 天, 避免 chart 时间轴无限长
}


def _trend_bucket_starts(range_: str, bucket: str) -> List[datetime]:
    """趋势图完整时间槽起点（本地时区 aware datetime，升序）。

    - ``today``: 本地当天 00:00 起 24 个小时槽
    - ``7d`` / ``30d`` / ``total``: 含今天在内的最近 N 个自然日零点

    补齐空槽让前端 hover 有稳定的「时段」概念；否则只有有数据的桶，
    X 轴会被压缩，用户无法查看零用量时段。

    2026-11-03: 改用 ``local_now()`` —— 之前的 naive ``datetime.now()``
    依赖隐式本地时区，与 SQLite ``strftime(...,'localtime')`` 的分桶
    靠巧合对齐；改成 aware 后偏移量显式携带，不再有 naive/aware 混用风险。
    """
    now = local_now()
    if bucket == "hour":
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return [day_start + timedelta(hours=i) for i in range(24)]
    days = _RANGE_TO_DAYS.get(range_, 7)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return [today - timedelta(days=i) for i in range(days - 1, -1, -1)]


def _ts_key(dt: datetime, bucket: str) -> str:
    """桶的本地墙钟键 —— 必须与 SQLite ``strftime(...,'localtime')`` 逐字相同."""
    if bucket == "hour":
        return dt.strftime("%Y-%m-%dT%H:00:00")
    return dt.strftime("%Y-%m-%dT00:00:00")


def _ts_iso(dt: datetime, bucket: str) -> str:
    """桶起始的 ISO8601（带 UTC 偏移）—— 前端 ``new Date(ts)`` 可正确解析。

    2026-11-03: 之前输出的是无时区后缀的 naive 本地串，跨时区消费者无从
    判断时区。改为带偏移的 ISO 后仍是本地墙钟时刻，图表刻度不变。
    """
    if bucket == "hour":
        normalized = dt.replace(minute=0, second=0, microsecond=0)
    else:
        normalized = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    # astimezone 同 tzinfo: 归一化 DST 切换边界处的偏移量。
    return normalized.astimezone(normalized.tzinfo).isoformat()


@router.get("/trend")
async def get_usage_trend(
    range: str = Query(  # noqa: A002
        "7d", pattern="^(today|7d|30d|total)$"
    ),
    session_id: Optional[str] = Query(None),
) -> Dict[str, Any]:
    """L8 PR-C (2026-09-09): 时间序列, 按桶聚合。

    返回 ``{range, bucket, series: [{ts, requests, prompt_tokens,
    completion_tokens, total_tokens, cached_tokens, cache_read_tokens,
    cache_creation_tokens, cost_usd, cache_hit_rate, known_requests,
    unknown_requests}]}``, ts 是桶起始**本地** ISO8601 (带 UTC 偏移, 形如
    "2026-09-09T07:00:00+08:00").

    bucket=today → hour (固定 24 槽); 7d/30d/total → day (固定 7/30/90 槽)。
    无数据的时段补零槽，保证前端 hover 能定位每个时间段。
    """
    try:
        from backend.data.database import _SQLITE_LOCK, get_database

        bucket = _RANGE_TO_BUCKET.get(range, "day")
        slots = _trend_bucket_starts(range, bucket)
        cutoff_ms = int(slots[0].timestamp() * 1000)
        with _SQLITE_LOCK:
            conn = get_database().get_connection()
            params: List[Any] = [cutoff_ms]
            where_session = ""
            if session_id is not None:
                where_session = " AND session_id = ?"
                params.append(session_id)
            fmt = "%Y-%m-%dT%H:00:00" if bucket == "hour" else "%Y-%m-%dT00:00:00"
            trunc_expr = "strftime(?, created_at / 1000, 'unixepoch', 'localtime')"
            fmt_params: List[Any] = [fmt]
            sql = (
                f"SELECT {trunc_expr} AS ts,"
                " COUNT(*) AS requests,"
                " COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,"
                " COALESCE(SUM(completion_tokens), 0) AS completion_tokens,"
                " COALESCE(SUM(total_tokens), 0) AS total_tokens,"
                " COALESCE(SUM(cached_tokens), 0) AS cached_tokens,"
                " COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,"
                " COALESCE(SUM(cache_creation_tokens), 0) AS cache_creation_tokens,"
                " SUM(CASE WHEN estimated_cost_usd IS NULL THEN 0 ELSE 1 END)"
                " AS known_requests,"
                " SUM(CASE WHEN estimated_cost_usd IS NULL THEN 1 ELSE 0 END)"
                " AS unknown_requests,"
                " COALESCE(SUM(estimated_cost_usd), 0) AS cost_usd"
                " FROM usage_events WHERE created_at >= ?"
                f"{where_session}"
                " GROUP BY ts ORDER BY ts ASC"
            )
            rows = conn.execute(sql, (*fmt_params, *params)).fetchall()
        by_ts = {str(row["ts"] or ""): row for row in rows}
        series: List[Dict[str, Any]] = []
        for slot in slots:
            key = _ts_key(slot, bucket)
            row = by_ts.get(key)
            prompt = int(row["prompt_tokens"] or 0) if row else 0
            creation = int(row["cache_creation_tokens"] or 0) if row else 0
            read = int(row["cache_read_tokens"] or 0) if row else 0
            eligible = prompt + creation
            hit_rate = round(read / eligible, 4) if eligible > 0 else 0.0
            series.append(
                {
                    "ts": _ts_iso(slot, bucket),
                    "requests": int(row["requests"] or 0) if row else 0,
                    "prompt_tokens": prompt,
                    "completion_tokens": int(row["completion_tokens"] or 0) if row else 0,
                    "total_tokens": int(row["total_tokens"] or 0) if row else 0,
                    "cached_tokens": int(row["cached_tokens"] or 0) if row else 0,
                    "cache_read_tokens": read,
                    "cache_creation_tokens": creation,
                    "cost_usd": round(float(row["cost_usd"] or 0), 6) if row else 0.0,
                    "cache_hit_rate": hit_rate,
                    "known_requests": int(row["known_requests"] or 0) if row else 0,
                    "unknown_requests": int(row["unknown_requests"] or 0) if row else 0,
                }
            )
        return {"range": range, "bucket": bucket, "series": series}
    except Exception as exc:  # noqa: BLE001
        return {
            "range": range,
            "bucket": _RANGE_TO_BUCKET.get(range, "day"),
            "series": [],
            "error": str(exc),
        }


@router.get("/export.csv", response_class=PlainTextResponse)
async def export_usage_csv(
    range: str = Query("total", pattern="^(today|7d|30d|total)$"),  # noqa: A002
    session_id: Optional[str] = Query(None),
) -> str:
    """L8 PR-C (2026-09-09): 导出 usage_events 为 CSV。

    表头固定, 列序: id, session_id, model, prompt_tokens, completion_tokens,
    total_tokens, cached_tokens, cache_read_tokens, cache_creation_tokens,
    estimated_cost_usd, endpoint_id, known_cost, first_token_ms, latency_ms,
    created_at_iso。

    范围由 ``range`` 限定 (默认 total)。``session_id`` 可选过滤。

    Task 5 (2026-09-15):
    - 增 ``endpoint_id`` 列 — 让导出可追溯到 model catalog endpoint
    - 增 ``known_cost`` 布尔列 (TRUE/FALSE) — 区分"未知成本"vs"零成本",
      避免旧版把 null 折合成 0.0 让使用者误以为已计费
    - ``estimated_cost_usd`` 为 null 时写空字符串而非 0.0
    """
    try:
        from backend.data.database import _SQLITE_LOCK, get_database

        days = _RANGE_TO_DAYS.get(range, 90)
        cutoff_ms = int(
            (datetime.now(timezone.utc) - timedelta(days=days)).timestamp() * 1000  # noqa: UP017 — datetime.UTC 是 Py 3.11+
        )
        with _SQLITE_LOCK:
            conn = get_database().get_connection()
            params: List[Any] = [cutoff_ms]
            where_session = ""
            if session_id is not None:
                where_session = " AND session_id = ?"
                params.append(session_id)
            rows = conn.execute(
                "SELECT id, session_id, model, prompt_tokens, completion_tokens,"
                " total_tokens, cached_tokens, cache_read_tokens,"
                " cache_creation_tokens, estimated_cost_usd, endpoint_id,"
                " first_token_ms, latency_ms, created_at"
                f" FROM usage_events WHERE created_at >= ?{where_session}"
                " ORDER BY created_at DESC",
                params,
            ).fetchall()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "id",
                "session_id",
                "model",
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "cached_tokens",
                "cache_read_tokens",
                "cache_creation_tokens",
                "estimated_cost_usd",
                "endpoint_id",
                "known_cost",
                "first_token_ms",
                "latency_ms",
                "created_at_iso",
            ]
        )
        for row in rows:
            created_ms = int(row["created_at"] or 0)
            cost = row["estimated_cost_usd"]
            writer.writerow(
                [
                    row["id"] or "",
                    row["session_id"] or "",
                    row["model"] or "",
                    int(row["prompt_tokens"] or 0),
                    int(row["completion_tokens"] or 0),
                    int(row["total_tokens"] or 0),
                    int(row["cached_tokens"] or 0),
                    int(row["cache_read_tokens"] or 0),
                    int(row["cache_creation_tokens"] or 0),
                    "" if cost is None else float(cost),
                    row["endpoint_id"] or "",
                    "TRUE" if cost is not None else "FALSE",
                    "" if row["first_token_ms"] is None else int(row["first_token_ms"]),
                    "" if row["latency_ms"] is None else int(row["latency_ms"]),
                    _iso_from_ms(created_ms),
                ]
            )
        return buf.getvalue()
    except Exception as exc:  # noqa: BLE001
        return f"# export failed: {exc}\n"
