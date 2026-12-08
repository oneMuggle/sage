"""X2：夜间静默共享策略（quiet_hours）纯函数单元测试。

被测模块被 ``backend/api/scheduled_router.py`` 的 pending 通知端点调用：
后端按本机时钟标注 ``in_window``，Electron 只负责展示与延后。

Python 3.8 兼容：本文件将被 cherry-pick 到 release/win7，不使用
PEP 604 联合类型写法。
"""

# ruff: noqa: DTZ001 — quiet hours 语义就是本机本地时钟（无时区），
# 测试必须构造 naive datetime 才能与实现保持同一时钟面。

from datetime import datetime

import pytest

from backend.services.quiet_hours import (
    DEFAULT_END_HOUR,
    DEFAULT_START_HOUR,
    is_within_quiet_hours,
    normalize_hour,
    resolve_quiet_hours,
)

pytestmark = pytest.mark.unit


class TestNormalizeHour:
    def test_valid_hour_passes_through(self):
        assert normalize_hour(7, DEFAULT_START_HOUR) == 7
        assert normalize_hour("23", DEFAULT_START_HOUR) == 23

    def test_out_of_range_falls_back_to_default(self):
        assert normalize_hour(-1, 8) == 8
        assert normalize_hour(24, 8) == 8

    def test_non_numeric_falls_back_to_default(self):
        assert normalize_hour(None, 22) == 22
        assert normalize_hour("abc", 22) == 22


class TestIsWithinQuietHours:
    def test_cross_midnight_window_late_evening(self):
        # 默认窗口 22→8：23:30 在窗口内
        assert is_within_quiet_hours(datetime(2026, 12, 8, 23, 30)) is True

    def test_cross_midnight_window_early_morning(self):
        assert is_within_quiet_hours(datetime(2026, 12, 9, 7, 59)) is True

    def test_cross_midnight_window_boundaries(self):
        # [22, 24) ∪ [0, 8)：22:00 在，08:00 不在，21:59 不在
        assert is_within_quiet_hours(datetime(2026, 12, 8, 22, 0)) is True
        assert is_within_quiet_hours(datetime(2026, 12, 9, 8, 0)) is False
        assert is_within_quiet_hours(datetime(2026, 12, 8, 21, 59)) is False

    def test_same_day_window(self):
        # 1→5：同日 [1, 5)
        assert is_within_quiet_hours(datetime(2026, 12, 8, 2, 0), 1, 5) is True
        assert is_within_quiet_hours(datetime(2026, 12, 8, 5, 0), 1, 5) is False
        assert is_within_quiet_hours(datetime(2026, 12, 8, 0, 30), 1, 5) is False

    def test_zero_length_window_is_never_quiet(self):
        assert is_within_quiet_hours(datetime(2026, 12, 8, 10, 0), 10, 10) is False


class TestResolveQuietHours:
    def test_disabled_never_in_window(self):
        block = resolve_quiet_hours(
            enabled=False, now=datetime(2026, 12, 8, 23, 30)
        )
        assert block["enabled"] is False
        assert block["in_window"] is False

    def test_enabled_in_window(self):
        block = resolve_quiet_hours(
            enabled=True, now=datetime(2026, 12, 8, 23, 30)
        )
        assert block["enabled"] is True
        assert block["in_window"] is True
        assert block["checked_at"] == "2026-12-08T23:30:00"

    def test_enabled_outside_window(self):
        block = resolve_quiet_hours(
            enabled=True, now=datetime(2026, 12, 8, 12, 0)
        )
        assert block["in_window"] is False

    def test_custom_window_and_invalid_fallback(self):
        block = resolve_quiet_hours(
            enabled=True,
            start_hour=99,
            end_hour="bad",
            now=datetime(2026, 12, 8, 23, 30),
        )
        # 非法输入回退默认窗口 22→8，23:30 仍在窗口内
        assert block["start_hour"] == DEFAULT_START_HOUR
        assert block["end_hour"] == DEFAULT_END_HOUR
        assert block["in_window"] is True
