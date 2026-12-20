# ruff: noqa: DTZ001 — 本地时区日期边界是有意语义（桌面应用按本地日切窗）
"""M2 时间双维：查询侧时间表达解析与时间窗检索信号（对标 Hindsight temporal）。

中文时间表达 → 时间窗 ``(start_ms, end_ms)``（左闭右开，毫秒 epoch，
本地时区）。含时间词的查询在检索时：
窗内命中优先（按相关性选）+ 时间桶铺开 + 时间邻近度乘性 boost。

设计约束：
- 纯逻辑、确定性（时钟通过 ``now_ms`` 注入，缺省 ``time_utils.now_ms``）；
- 只认高置信表达（显式年月日 / 相对年/月/周/日 / 最近 N 天），
  不认识的文本返回 ``None`` —— 宁可不解析，不误伤普通查询。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from backend.memory.time_utils import now_ms as _default_now_ms

#: 时间桶数（hindsight temporal spreading 简化：每桶取最强匹配优先）
DEFAULT_BUCKETS = 5

#: temporal_proximity 乘性 boost 的 α（±10%：中心 1.1 / 边缘 0.9）
TEMPORAL_BOOST_ALPHA = 0.20

_DAY_MS = 86_400_000


@dataclass(frozen=True)
class TemporalWindow:
    """查询解析出的时间窗（毫秒 epoch，左闭右开）。"""

    start_ms: int
    end_ms: int
    label: str

    def contains(self, ts_ms: Any) -> bool:
        """ts 是否落在窗内（容忍秒级脏数据，经 to_ms 归一）。"""
        from backend.memory.time_utils import to_ms

        ms = to_ms(ts_ms)
        if ms is None:
            return False
        return self.start_ms <= ms < self.end_ms


def _ms(dt: datetime) -> int:
    """本地时区 datetime → 毫秒 epoch。"""
    return int(dt.timestamp() * 1000)


def _day_window(dt: datetime, label: str) -> TemporalWindow:
    start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return TemporalWindow(_ms(start), _ms(start + timedelta(days=1)), label)


def _month_window(year: int, month: int, label: str) -> TemporalWindow:
    start = datetime(year, month, 1)
    end = (
        datetime(year + 1, 1, 1) if month == 12 else datetime(year, month + 1, 1)
    )
    return TemporalWindow(_ms(start), _ms(end), label)


def _year_window(year: int, label: str) -> TemporalWindow:
    return TemporalWindow(
        _ms(datetime(year, 1, 1)), _ms(datetime(year + 1, 1, 1)), label
    )


def _week_window(monday: datetime, label: str) -> TemporalWindow:
    start = monday.replace(hour=0, minute=0, second=0, microsecond=0)
    return TemporalWindow(_ms(start), _ms(start + timedelta(days=7)), label)


# 显式日期：2023年5月3日 / 2023年5月 / 2023年 / 2023-05-03 / 2023-05
_RE_YMD = re.compile(r"(\d{4})\s*[年\-/]\s*(\d{1,2})\s*[月\-/]\s*(\d{1,2})\s*[日号]?")
_RE_YM = re.compile(r"(\d{4})\s*[年\-/]\s*(\d{1,2})\s*月?")
_RE_YEAR = re.compile(r"(?<!\d)(\d{4})\s*年")
# 最近 N 天/周/月/年
_RE_RECENT = re.compile(
    r"(?:最)?近\s*(\d+|[一二两三四五六七八九十]+)\s*(天|日|周|星期|个月|月|年)"
)
_RE_RECENT_WORD = re.compile(r"(?:最)?近(一周|一个月|一年|几天)")
# 相对日期词
_RE_DAY_WORD = re.compile(r"(今天|今日|昨天|昨日|前天)")
_RE_WEEK_WORD = re.compile(r"(上周|这周|本周|下周)")
_RE_MONTH_WORD = re.compile(r"(上个月|上月|这个月|本月|下个月)")
_RE_YEAR_WORD = re.compile(r"(今年|去年|前年)")

_CN_NUM = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


def _to_int(raw: str) -> Optional[int]:
    raw = raw.strip()
    if raw.isdigit():
        return int(raw)
    if raw in _CN_NUM:
        return _CN_NUM[raw]
    if "十" in raw:  # 十..九十九（十二 / 二十 / 二十五）
        tens_part, _, ones_part = raw.partition("十")
        tens = _CN_NUM.get(tens_part, 1) if tens_part else 1
        ones = _CN_NUM.get(ones_part, 0) if ones_part else 0
        return tens * 10 + ones
    return None


def parse_temporal_window(  # noqa: PLR0911 — 按优先级逐类早退，可读性优先
    query: str, now_ms: Optional[int] = None
) -> Optional[TemporalWindow]:
    """解析查询中的时间表达为时间窗；无高置信时间词返回 None。"""
    if not query or not query.strip():
        return None
    now = now_ms if now_ms is not None else _default_now_ms()
    ref = datetime.fromtimestamp(now / 1000.0)

    # 1) 显式 年月日（最高置信）
    m = _RE_YMD.search(query)
    if m:
        try:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            return _day_window(datetime(y, mo, d), m.group(0))
        except ValueError:
            pass
    # 2) 显式 年月（2023年5月 / 2023-05）
    m = _RE_YM.search(query)
    if m:
        try:
            y, mo = int(m.group(1)), int(m.group(2))
            return _month_window(y, mo, m.group(0))
        except ValueError:
            pass
    # 3) 显式年（2023年）
    m = _RE_YEAR.search(query)
    if m:
        try:
            return _year_window(int(m.group(1)), m.group(0))
        except (ValueError, OverflowError):
            pass

    # 4) 最近 N 天/周/月/年
    m = _RE_RECENT.search(query) or _RE_RECENT_WORD.search(query)
    if m:
        label = m.group(0)
        if "周" in label or "星期" in label:
            days = 7
        elif "个月" in label or "月" in label:
            days = 30
        elif "年" in label:
            days = 365
        else:
            days = 1
        if m.re is _RE_RECENT:
            n = _to_int(m.group(1)) or 1
        else:
            word = m.group(1)
            n = 3 if word == "几天" else 1
        span = days * max(n, 1)
        return TemporalWindow(now - span * _DAY_MS, now + 1, label)

    # 5) 相对年
    m = _RE_YEAR_WORD.search(query)
    if m:
        word = m.group(1)
        year = ref.year - {"今年": 0, "去年": 1, "前年": 2}[word]
        return _year_window(year, word)

    # 6) 相对月
    m = _RE_MONTH_WORD.search(query)
    if m:
        word = m.group(1)
        offset = {"上个月": -1, "上月": -1, "这个月": 0, "本月": 0, "下个月": 1}[word]
        month = ref.month + offset
        year = ref.year
        if month < 1:
            month, year = 12, year - 1
        elif month > 12:
            month, year = 1, year + 1
        return _month_window(year, month, word)

    # 7) 相对周（周一为一周起点）
    m = _RE_WEEK_WORD.search(query)
    if m:
        word = m.group(1)
        monday = ref - timedelta(days=ref.weekday())
        offset_weeks = {"上周": -1, "这周": 0, "本周": 0, "下周": 1}[word]
        return _week_window(monday + timedelta(weeks=offset_weeks), word)

    # 8) 相对日
    m = _RE_DAY_WORD.search(query)
    if m:
        word = m.group(1)
        offset_days = {"今天": 0, "今日": 0, "昨天": -1, "昨日": -1, "前天": -2}[word]
        return _day_window(ref + timedelta(days=offset_days), word)

    return None


def temporal_proximity(ts_ms: Any, window: TemporalWindow) -> float:
    """时间邻近度 ∈ [0,1]：窗中心 1.0，窗边缘 0.0（线性）。

    无法解析/落在窗外的返回 0.0。
    """
    from backend.memory.time_utils import to_ms

    ms = to_ms(ts_ms)
    if ms is None:
        return 0.0
    span = window.end_ms - window.start_ms
    if span <= 0:
        return 0.0
    center = (window.start_ms + window.end_ms) / 2.0
    half = span / 2.0
    dist = abs(ms - center)
    if dist > half:
        return 0.0
    return max(0.0, 1.0 - dist / half)


def temporal_boost(
    ts_ms: Any, window: TemporalWindow, alpha: float = TEMPORAL_BOOST_ALPHA
) -> float:
    """时间邻近度乘性 boost：1 + α·(proximity − 0.5)（±10%）。"""
    return 1.0 + alpha * (temporal_proximity(ts_ms, window) - 0.5)


def bucket_index(
    ts_ms: Any, window: TemporalWindow, buckets: int = DEFAULT_BUCKETS
) -> int:
    """时间桶下标 ∈ [0, buckets-1]；落在窗外/无时间返回 -1。"""
    from backend.memory.time_utils import to_ms

    ms = to_ms(ts_ms)
    if ms is None or not window.contains(ms):
        return -1
    span = max(window.end_ms - window.start_ms, 1)
    idx = int((ms - window.start_ms) * buckets / span)
    return min(max(idx, 0), buckets - 1)


def spread_by_buckets(
    items: List[Dict[str, Any]],
    window: TemporalWindow,
    buckets: int = DEFAULT_BUCKETS,
) -> List[Dict[str, Any]]:
    """时间桶铺开（hindsight temporal spreading 简化版）。

    输入 items 已按得分降序。输出顺序：先每个非空桶的**最强匹配**各取一条
    （按该条得分降序），再按原得分顺序补齐其余 —— 「2023 年发生了什么」
    会覆盖全年而不是聚在最密的一段。

    没有 occurred_at 的条目（bucket=-1）全部视为「其余」。
    """
    first_per_bucket: Dict[int, Dict[str, Any]] = {}
    rest: List[Dict[str, Any]] = []
    for item in items:
        b = bucket_index(item.get("occurred_at"), window, buckets)
        if b >= 0 and b not in first_per_bucket:
            first_per_bucket[b] = item
        else:
            rest.append(item)
    spread = sorted(
        first_per_bucket.values(),
        key=_item_sort_score,
        reverse=True,
    )
    return spread + rest


def _item_sort_score(item: Dict[str, Any]) -> float:
    """条目得分：优先 final_score，其次 composite_score / score / rrf_score。"""
    for key in ("final_score", "composite_score", "score", "rrf_score"):
        value = item.get(key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                return 0.0
    return 0.0


__all__ = [
    "DEFAULT_BUCKETS",
    "TEMPORAL_BOOST_ALPHA",
    "TemporalWindow",
    "bucket_index",
    "parse_temporal_window",
    "spread_by_buckets",
    "temporal_boost",
    "temporal_proximity",
]
