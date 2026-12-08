"""夜间静默时段的共享策略（X2：从 Electron 下沉到后端）。

Electron 一直握有唯一实现（``notificationPrefs.isWithinQuietHours``：
22:00–08:00，跨午夜判断）。X2 把它下沉为后端共享策略：
``GET /scheduled/notifications/pending`` 在响应中返回 ``quiet_hours`` 注释块
（窗口配置 + ``in_window`` + 服务器检查时间戳），Electron 主进程优先信任
后端标注，本地时钟判断只作旧后端兜底 —— 消费方（Electron / 未来其它客户端）
只负责展示与延后，不再各自实现窗口逻辑。

Python 3.8 兼容：本文件将被 cherry-pick 到 release/win7 分支，不使用
PEP 604 联合类型写法。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional

#: 默认静默窗口（与 Electron 既有实现一致）：22:00 起，08:00 止。
DEFAULT_START_HOUR = 22
DEFAULT_END_HOUR = 8


def normalize_hour(value: Any, default: int) -> int:
    """把任意输入归一为 0..23 的整点；非法输入回退默认值。"""
    try:
        hour = int(value)
    except (TypeError, ValueError):
        return default
    if hour < 0 or hour > 23:
        return default
    return hour


def is_within_quiet_hours(
    now: datetime,
    start_hour: int = DEFAULT_START_HOUR,
    end_hour: int = DEFAULT_END_HOUR,
) -> bool:
    """判断 ``now`` 是否落在静默窗口内（支持跨午夜窗口）。

    - ``start == end``：视为空窗口，永不在窗口内（与"全天静默"区分）。
    - ``start < end``：同日窗口 ``[start, end)``。
    - ``start > end``：跨午夜窗口 ``[start, 24) ∪ [0, end)``（默认 22→8）。
    """
    start = normalize_hour(start_hour, DEFAULT_START_HOUR)
    end = normalize_hour(end_hour, DEFAULT_END_HOUR)
    if start == end:
        return False
    hour = now.hour
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end


def resolve_quiet_hours(
    enabled: Optional[bool] = False,
    start_hour: Any = DEFAULT_START_HOUR,
    end_hour: Any = DEFAULT_END_HOUR,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """生成 pending 响应的 ``quiet_hours`` 注释块。

    后端只按本机时钟标注"当前是否静默"；是否启用与窗口参数由客户端
    （Electron 设置页）通过查询参数传入。
    """
    checked = now if now is not None else datetime.now()
    start = normalize_hour(start_hour, DEFAULT_START_HOUR)
    end = normalize_hour(end_hour, DEFAULT_END_HOUR)
    is_enabled = bool(enabled)
    return {
        "enabled": is_enabled,
        "start_hour": start,
        "end_hour": end,
        "in_window": is_enabled and is_within_quiet_hours(checked, start, end),
        "checked_at": checked.isoformat(),
    }


__all__ = [
    "DEFAULT_END_HOUR",
    "DEFAULT_START_HOUR",
    "is_within_quiet_hours",
    "normalize_hour",
    "resolve_quiet_hours",
]
