"""自然语言 / 简化 schedule 解析（S8，批次 2A）。

把用户常见的调度表达解析为 Sage 现有 `schedule` 结构：

- 5 段 cron：原样返回 (`{"kind":"recurring","cron":...}`)
- ISO-8601 / `in 30m` / `30分钟后`：一次性 epoch 毫秒（相对时间由服务端锚定）
- `every 30m` / 裸 `30m`：recurring cron
- `daily at 9am` / `every day at 09:00` / `每天 9:00`：每日
- `weekdays at 9am` / `工作日 9点`：周一至周五
- `every monday at 9am` / `每周一 9:00`：每周指定日
- `every 2 hours` / `每 2 小时` / `每30分钟`：间隔型 cron

设计约束：纯函数、无 I/O；相对时间以调用方传入的 `now` 为准。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from croniter import croniter

from backend.utils.timezones import local_timezone


class ScheduleParseError(ValueError):
    """无法识别的 schedule 文本。"""


_DURATION_RE = re.compile(
    r"^(?:in\s+)?(\d+)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|"
    r"h|hr|hrs|hour|hours|d|day|days)$",
    re.IGNORECASE,
)
_CN_DURATION_RE = re.compile(r"^(\d+)\s*(秒|分钟|分|小时|时|天)$")
_EVERY_INTERVAL_RE = re.compile(
    r"^every\s+(\d+)\s*(m|h|d|minutes?|hours?|days?)$", re.IGNORECASE
)
_CN_EVERY_INTERVAL_RE = re.compile(r"^每\s*(\d+)?\s*(分钟|小时|天)(?:一次)?$")
_WEEKDAY_EN = {
    "monday": 1,
    "tuesday": 2,
    "wednesday": 3,
    "thursday": 4,
    "friday": 5,
    "saturday": 6,
    "sunday": 0,
}
_WEEKDAY_CN = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "日": 0,
    "天": 0,
}


def _validate_hhmm(hour: int, minute: int) -> Optional[tuple]:
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


def _parse_time_token(token: str) -> Optional[tuple]:
    """解析 ``9am`` / ``9:30am`` / ``09:00`` / ``9点`` / ``21点半``。"""
    text = token.strip().lower()
    if not text:
        return None
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)", text)
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        if match.group(3) == "pm" and hour < 12:
            hour += 12
        if match.group(3) == "am" and hour == 12:
            hour = 0
        return _validate_hhmm(hour, minute)
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if match:
        return _validate_hhmm(int(match.group(1)), int(match.group(2)))
    match = re.fullmatch(r"(\d{1,2})\s*[点时](半)?", text)
    if match:
        minute = 30 if match.group(2) else 0
        return _validate_hhmm(int(match.group(1)), minute)
    return None


def _normalize_unit(unit: str) -> str:
    """把中英文时间单位归一化为 s/m/h/d。"""
    text = unit.strip().lower()
    if text in ("秒",) or text.startswith("s"):
        return "s"
    if text in ("分钟", "分") or text.startswith("m") and not text.startswith("month"):
        return "m"
    if text in ("小时", "时") or text.startswith("h"):
        return "h"
    return "d"


def _duration_to_cron(value: int, unit: str) -> str:
    unit = _normalize_unit(unit)
    if unit == "m":
        if value <= 0 or value > 59:
            raise ScheduleParseError("分钟间隔必须在 1–59 之间")
        return f"*/{value} * * * *"
    if unit == "h":
        if value <= 0 or value > 23:
            raise ScheduleParseError("小时间隔必须在 1–23 之间")
        return f"0 */{value} * * *"
    if value <= 0 or value > 28:
        raise ScheduleParseError("天间隔必须在 1–28 之间")
    return f"0 0 */{value} * *"


def _duration_delta(value: int, unit: str) -> timedelta:
    unit = _normalize_unit(unit)
    if unit == "s":
        return timedelta(seconds=value)
    if unit == "m":
        return timedelta(minutes=value)
    if unit == "h":
        return timedelta(hours=value)
    return timedelta(days=value)


def _extract_time(text: str, patterns: List[str]) -> Optional[tuple]:
    for pattern in patterns:
        match = re.match(pattern, text, re.IGNORECASE)
        if match:
            return _parse_time_token(match.group(1))
    return None


def parse_schedule_text(  # noqa: PLR0911 — 多种输入形态各自早返回
    text: str, now: Optional[datetime] = None
) -> Dict[str, Any]:
    """解析调度文本，返回 ``SchedulerService.add_task`` 接受的 schedule dict。"""
    raw = (text or "").strip()
    if not raw:
        raise ScheduleParseError("schedule 文本不能为空")
    reference = now or datetime.now(local_timezone())

    if len(raw.split()) == 5 and croniter.is_valid(raw):
        return {"kind": "recurring", "cron": raw}

    lowered = raw.lower()

    try:
        parsed_dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        parsed_dt = None
    if parsed_dt is not None:
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=local_timezone())
        return {"kind": "once", "at": int(parsed_dt.timestamp() * 1000)}

    # in 30m / 30分钟后 → 一次性
    cn_explicit = raw.endswith("后")
    cn_body = raw[:-1].strip() if cn_explicit else raw
    match = _DURATION_RE.match(lowered)
    if match and (lowered.startswith("in ") or cn_explicit):
        when = reference + _duration_delta(int(match.group(1)), match.group(2))
        return {"kind": "once", "at": int(when.timestamp() * 1000)}
    match = _CN_DURATION_RE.match(cn_body)
    if match and cn_explicit:
        when = reference + _duration_delta(int(match.group(1)), match.group(2))
        return {"kind": "once", "at": int(when.timestamp() * 1000)}

    # every 30m / 30m / every 2 hours / 每30分钟
    interval_match = _EVERY_INTERVAL_RE.match(lowered)
    if interval_match:
        return {
            "kind": "recurring",
            "cron": _duration_to_cron(
                int(interval_match.group(1)), interval_match.group(2)
            ),
        }
    cn_every = _CN_EVERY_INTERVAL_RE.match(raw)
    if cn_every:
        value = int(cn_every.group(1) or 1)
        return {
            "kind": "recurring",
            "cron": _duration_to_cron(value, cn_every.group(2)),
        }
    bare_duration = _DURATION_RE.match(lowered)
    if bare_duration:
        return {
            "kind": "recurring",
            "cron": _duration_to_cron(
                int(bare_duration.group(1)), bare_duration.group(2)
            ),
        }

    # daily / weekdays / 每天 / 工作日
    daily_time = _extract_time(
        lowered, [r"^(?:every\s+day\s+|daily\s+)(?:at\s+)?(.+)$"]
    )
    if daily_time:
        hour, minute = daily_time
        return {"kind": "recurring", "cron": f"{minute} {hour} * * *"}
    weekday_time = _extract_time(
        lowered, [r"^(?:weekdays?|every\s+weekday)\s+(?:at\s+)?(.+)$"]
    )
    if weekday_time:
        hour, minute = weekday_time
        return {"kind": "recurring", "cron": f"{minute} {hour} * * 1-5"}
    cn_daily = re.match(r"^每天\s*(.+)$", raw)
    if cn_daily:
        hhmm = _parse_time_token(cn_daily.group(1))
        if hhmm:
            return {
                "kind": "recurring",
                "cron": f"{hhmm[1]} {hhmm[0]} * * *",
            }
    cn_weekday = re.match(r"^(?:每个)?工作日\s*(.+)$", raw)
    if cn_weekday:
        hhmm = _parse_time_token(cn_weekday.group(1))
        if hhmm:
            return {
                "kind": "recurring",
                "cron": f"{hhmm[1]} {hhmm[0]} * * 1-5",
            }

    # every <weekday> at 9am / 每周一 9:00
    en_weekday = re.match(
        r"^every\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
        r"\s+(?:at\s+)?(.+)$",
        lowered,
    )
    if en_weekday:
        hhmm = _parse_time_token(en_weekday.group(2))
        if hhmm:
            dow = _WEEKDAY_EN[en_weekday.group(1)]
            return {
                "kind": "recurring",
                "cron": f"{hhmm[1]} {hhmm[0]} * * {dow}",
            }
    cn_weekday_specific = re.match(r"^每周([一二三四五六日天])\s*(.+)$", raw)
    if cn_weekday_specific:
        hhmm = _parse_time_token(cn_weekday_specific.group(2))
        if hhmm:
            dow = _WEEKDAY_CN[cn_weekday_specific.group(1)]
            return {
                "kind": "recurring",
                "cron": f"{hhmm[1]} {hhmm[0]} * * {dow}",
            }

    raise ScheduleParseError(
        "无法识别 schedule 文本；支持：5 段 cron、ISO 时间、in 30m、"
        "every 30m、daily at 9am、weekdays at 9am、every monday at 9am、"
        "每天 9:00、工作日 9:00、每周一 9:00"
    )


__all__ = ["ScheduleParseError", "parse_schedule_text"]
