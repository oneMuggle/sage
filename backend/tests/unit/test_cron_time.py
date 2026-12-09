"""S9：时区感知的 cron 下次触发计算（backend.services.cron_time）。

覆盖：任务墙钟语义下的基础计算、naive/aware now 的时区解释、
DST fall-back 重复小时取更早候选、spring-forward 缺失时刻跳过。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.unit

try:  # py3.9+，win7 py38 用 backports 兜底（与 backend.utils.timezones 一致）
    from zoneinfo import ZoneInfo  # py38-ok except ImportError 兜底 backports.zoneinfo
except ImportError:  # pragma: no cover — py38 compat
    from backports.zoneinfo import ZoneInfo  # type: ignore[no-redef]


def _tz(name: str):
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 — 缺 tzdata 时整组跳过
        pytest.skip(f"tzdata unavailable for {name}")


# ruff: noqa: DTZ001 — naive 墙钟时间正是被测语义（DST 存在性判定）


def test_next_cron_ms_uses_task_wall_clock():
    from backend.services.cron_time import next_cron_ms

    shanghai = _tz("Asia/Shanghai")
    now = datetime(2026, 12, 8, 5, 0, tzinfo=shanghai)
    result = next_cron_ms("0 4 * * *", shanghai, now=now)
    expected = datetime(2026, 12, 9, 4, 0, tzinfo=shanghai)
    assert result == int(expected.timestamp() * 1000)


def test_naive_now_is_interpreted_in_task_timezone():
    from backend.services.cron_time import next_cron_ms

    shanghai = _tz("Asia/Shanghai")
    result = next_cron_ms("0 4 * * *", shanghai, now=datetime(2026, 12, 8, 5, 0))
    expected = datetime(2026, 12, 9, 4, 0, tzinfo=shanghai)
    assert result == int(expected.timestamp() * 1000)


def test_aware_now_is_converted_to_task_timezone():
    from backend.services.cron_time import next_cron_ms

    shanghai = _tz("Asia/Shanghai")
    # UTC 21:00 = 上海次日 05:00
    now_utc = datetime(2026, 12, 7, 21, 0, tzinfo=timezone.utc)  # noqa: UP017 — datetime.UTC 是 Py 3.11+
    result = next_cron_ms("0 4 * * *", shanghai, now=now_utc)
    expected = datetime(2026, 12, 9, 4, 0, tzinfo=shanghai)
    assert result == int(expected.timestamp() * 1000)


def test_dst_fall_back_prefers_earlier_candidate():
    from backend.services.cron_time import next_cron_ms

    ny = _tz("America/New_York")
    # 2026-11-01 01:00–02:00 墙钟重复两次；01:30 应取更早的 EDT(-04:00)。
    now = datetime(2026, 11, 1, 0, 0, tzinfo=ny)
    result = next_cron_ms("30 1 * * *", ny, now=now)
    earlier = datetime(2026, 11, 1, 1, 30, tzinfo=ny)  # fold=0
    assert result == int(earlier.timestamp() * 1000)
    back = datetime.fromtimestamp(result / 1000, ny)
    assert back.replace(tzinfo=None) == datetime(2026, 11, 1, 1, 30)
    assert back.utcoffset() == timedelta(hours=-4)


def test_dst_spring_forward_skips_missing_wall_clock():
    from backend.services.cron_time import next_cron_ms

    ny = _tz("America/New_York")
    # 2026-03-08 02:30 不存在（02:00 → 03:00），下一个有效槽位是次日 02:30 EDT。
    now = datetime(2026, 3, 8, 0, 0, tzinfo=ny)
    result = next_cron_ms("30 2 * * *", ny, now=now)
    expected = datetime(2026, 3, 9, 2, 30, tzinfo=ny)
    assert result == int(expected.timestamp() * 1000)
    back = datetime.fromtimestamp(result / 1000, ny)
    assert back.replace(tzinfo=None) == datetime(2026, 3, 9, 2, 30)


def test_wall_clock_exists_detects_dst_gap():
    from backend.services.cron_time import wall_clock_exists

    ny = _tz("America/New_York")
    gap = datetime(2026, 3, 8, 2, 30, tzinfo=ny)
    ok = datetime(2026, 3, 8, 3, 30, tzinfo=ny)
    assert wall_clock_exists(gap) is False
    assert wall_clock_exists(ok) is True
    assert wall_clock_exists(datetime(2026, 3, 8, 2, 30)) is True  # naive 放行
