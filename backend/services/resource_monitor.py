# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""系统资源水位监控。

用于两类准入判断（v36 任务系统可靠性批次）：

- ``EXECUTION_CONDITIONS`` 里的 ``RESOURCE`` 条件（此前是恒定 True 的空壳）；
- 闲时任务 dispatch 的资源门：CPU/内存/磁盘压力高时本轮不领取新任务，
  任务保持 QUEUED 且不消耗重试。

psutil 是资源门的明确依赖：未安装时判定为不可用，避免静默放行。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

#: 默认水位阈值（百分比）。
DEFAULT_CPU_MAX_PERCENT = 90.0
DEFAULT_MEMORY_MAX_PERCENT = 90.0
DEFAULT_DISK_MAX_PERCENT = 95.0

_psutil: Any = None
_psutil_checked = False


def _load_psutil() -> Optional[Any]:
    global _psutil, _psutil_checked
    if not _psutil_checked:
        _psutil_checked = True
        try:
            import psutil

            _psutil = psutil
        except Exception:  # noqa: BLE001 — 依赖缺失在资源门处显式阻塞
            _psutil = None
            logger.info(
                "psutil unavailable; RESOURCE conditions and off-peak "
                "resource gate will block"
            )
    return _psutil


def resource_snapshot() -> Dict[str, Any]:
    """返回 CPU/内存/磁盘水位快照（psutil 缺失时 available=False）。"""
    psutil = _load_psutil()
    if psutil is None:
        return {
            "psutil": False,
            "available": False,
            "unavailable_reason": "psutil unavailable",
            "cpu_percent": None,
            "memory_percent": None,
            "disk_percent": None,
        }
    try:
        cpu = psutil.cpu_percent(interval=None)
        memory = psutil.virtual_memory().percent
        disk = psutil.disk_usage("/").percent
        return {
            "psutil": True,
            "available": True,
            "cpu_percent": float(cpu),
            "memory_percent": float(memory),
            "disk_percent": float(disk),
        }
    except Exception:  # noqa: BLE001 — 采样失败同样阻塞资源门
        logger.warning("resource snapshot failed; treating as unavailable", exc_info=True)
        return {
            "psutil": True,
            "available": False,
            "unavailable_reason": "resource sample failed",
            "cpu_percent": None,
            "memory_percent": None,
            "disk_percent": None,
        }


def is_resource_available(
    cpu_percent_max: float = DEFAULT_CPU_MAX_PERCENT,
    memory_percent_max: float = DEFAULT_MEMORY_MAX_PERCENT,
    disk_percent_max: float = DEFAULT_DISK_MAX_PERCENT,
) -> bool:
    """资源水位是否低于阈值（psutil 缺失/采样失败时拒绝）。"""
    snapshot = resource_snapshot()
    if snapshot.get("available") is not True:
        logger.info(
            "resource gate blocked: %s",
            snapshot.get("unavailable_reason", "resource monitor unavailable"),
        )
        return False
    checks = (
        (snapshot.get("cpu_percent"), cpu_percent_max),
        (snapshot.get("memory_percent"), memory_percent_max),
        (snapshot.get("disk_percent"), disk_percent_max),
    )
    for value, limit in checks:
        if value is not None and float(value) >= float(limit):
            logger.info(
                "resource gate blocked: value=%.1f limit=%.1f", value, limit
            )
            return False
    return True


__all__ = [
    "DEFAULT_CPU_MAX_PERCENT",
    "DEFAULT_MEMORY_MAX_PERCENT",
    "DEFAULT_DISK_MAX_PERCENT",
    "is_resource_available",
    "resource_snapshot",
]
