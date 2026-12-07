# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""容量组域模型（O10）。

对标 openclaw ``CommandLaneGroupSpec``：把此前"各自为政"的后台子系统
（闲时任务 / 进化任务 / 审阅队列 / 记忆提取）纳入统一的容量组。

核心语义：

- **预留槽**：每个容量组有自己的 ``reserved_slots``（预留槽位），兄弟组
  不可借用——闲时任务再多也占不到进化任务的槽位。
- **组内子通道**：组内可再切子通道（如 ``evolution/heavy``），子通道的
  预留从组总额中扣除；子通道空闲时其预留槽**不可**被同组兄弟通道占用。
- **全局总预算**：所有组预留槽之和即 ``background_total``；任一时刻在跑的
  后台子系统总数不超过该预算。

本模块为纯数据定义；租约存取见 ``backend/data/capacity_repository.py``，
准入逻辑见 ``backend/services/capacity.py``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Dict, Optional


class CapacityGroup(str, Enum):
    """容量组（每个组持有独立预留槽）。"""

    OFF_PEAK = "off_peak"
    EVOLUTION = "evolution"
    REVIEW = "review"
    MEMORY = "memory"

    def __str__(self) -> str:
        """固定为枚举值（Python 3.11 起 mixin 枚举的 f-string 表现会变）。"""
        return self.value


class CapacityLane(str, Enum):
    """组内子通道（预留不可被兄弟通道借用）。"""

    EVOLUTION_HEAVY = "evolution/heavy"

    def __str__(self) -> str:
        """固定为枚举值。"""
        return self.value


#: 默认容量规格：(group_key, lane_key, reserved_slots)。
#:
#: 各组预留槽之和 = 全局总预算 6；``evolution/heavy`` 的 1 个槽从
#: evolution 组的 2 个槽中扣除（兄弟通道不可借用）。
DEFAULT_GROUP_SPECS = (
    (CapacityGroup.OFF_PEAK.value, "", 2),
    (CapacityGroup.EVOLUTION.value, "", 2),
    (CapacityGroup.EVOLUTION.value, CapacityLane.EVOLUTION_HEAVY.value, 1),
    (CapacityGroup.REVIEW.value, "", 1),
    (CapacityGroup.MEMORY.value, "", 1),
)

#: 组内子通道预留槽的键（``lane_key=''`` 表示组总额行）。
LANE_KEY_GROUP_TOTAL = ""


@dataclass(frozen=True)
class CapacityLease:
    """一次容量占用租约。"""

    lease_id: str
    group: str
    lane: str
    holder: str
    acquired_at: datetime
    expires_at: datetime
    #: 未落库的租约（数据库不可用时的放行凭证），释放时直接忽略。
    untracked: bool = False


@dataclass(frozen=True)
class CapacityStatus:
    """容量组当前占用情况（诊断 / API 用）。"""

    group: str
    #: 组总额（预留槽）。
    reserved_slots: int
    #: 组内子通道预留（lane → 预留槽）。
    lane_reservations: Dict[str, int] = field(default_factory=dict)
    #: 组内当前在用槽数。
    in_use: int = 0
    #: 子通道在用槽数（lane → 在用）。
    in_use_by_lane: Dict[str, int] = field(default_factory=dict)
    #: 全局总预算（所有组预留之和）。
    total_budget: int = 0
    #: 全局当前在用。
    global_in_use: int = 0

    @property
    def available(self) -> int:
        """本组当前还能再占用的槽数（不含全局约束）。"""
        return max(0, self.reserved_slots - self.in_use)

    @property
    def exhausted(self) -> bool:
        """本组是否已无余量。"""
        return self.available <= 0

    def to_dict(self) -> Dict[str, object]:
        """转换为字典（用于 JSON 响应）。"""
        return {
            "group": self.group,
            "reserved_slots": self.reserved_slots,
            "lane_reservations": dict(self.lane_reservations),
            "in_use": self.in_use,
            "in_use_by_lane": dict(self.in_use_by_lane),
            "total_budget": self.total_budget,
            "global_in_use": self.global_in_use,
            "available": self.available,
            "exhausted": self.exhausted,
        }


@dataclass(frozen=True)
class CapacityDenial:
    """准入被拒的原因（可观测；不抛异常）。"""

    group: str
    lane: str
    reason: str
    detail: Optional[str] = None

    def to_dict(self) -> Dict[str, object]:
        """转换为字典。"""
        return {
            "group": self.group,
            "lane": self.lane,
            "reason": self.reason,
            "detail": self.detail,
        }


__all__ = [
    "DEFAULT_GROUP_SPECS",
    "LANE_KEY_GROUP_TOTAL",
    "CapacityDenial",
    "CapacityGroup",
    "CapacityLane",
    "CapacityLease",
    "CapacityStatus",
]
