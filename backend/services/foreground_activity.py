"""前台对话活跃度探测。

目标调度服务不直接依赖 FastAPI app；组合根在启动时注入探测函数，
让 idle 条件能够区分“用户没在 Sage 窗口操作”和“Sage 仍在生成用户回合”。
"""

from __future__ import annotations

from typing import Callable, Optional

_probe: Optional[Callable[[], bool]] = None


def configure_foreground_activity_probe(
    probe: Optional[Callable[[], bool]],
) -> None:
    """由进程组合根注入前台活跃探测；传 None 表示清除。"""
    global _probe
    _probe = probe


def reset_foreground_activity_probe() -> None:
    """清除探测函数（测试隔离用）。"""
    configure_foreground_activity_probe(None)


def has_active_foreground_activity() -> bool:
    """当前是否有用户前台对话流仍在执行。

    未配置探测函数时返回 False，用于独立服务/单元测试；正式后端在启动时
    必定通过 ``configure_foreground_activity_probe`` 接入 StreamRegistry。
    """
    if _probe is None:
        return False
    return bool(_probe())


__all__ = [
    "configure_foreground_activity_probe",
    "has_active_foreground_activity",
    "reset_foreground_activity_probe",
]
