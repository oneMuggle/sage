# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""会话目标续跑领域模型（TEC M1）。

``SessionTarget``：一条"某会话正在续跑某目标"的 durable 记录。

相位（durable，落库可见）与授权（armed，进程内）刻意分离（设计决策 D2）：
- ``phase`` 描述目标续跑到了哪一步：active / paused / blocked / complete；
- ``armed`` 只存在于 ``GoalContinuationDriver`` 进程内，进程重启即清空，
  意味着会话恢复/分叉后绝不自动继承续跑权，必须由人再次显式 resume。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

#: 续跑相位（durable）
PHASE_ACTIVE = "active"      # 持续续跑中，等下一次空闲结算即开下一轮
PHASE_PAUSED = "paused"      # 预算耗尽 / 用户暂停，保留记录等待 resume
PHASE_BLOCKED = "blocked"    # 连续多轮无推进（M2 Verifier 闸门用）
PHASE_COMPLETE = "complete"  # 目标已完成（终态）

ALL_PHASES = (PHASE_ACTIVE, PHASE_PAUSED, PHASE_BLOCKED, PHASE_COMPLETE)

#: 连续多少轮毫无推进就把会话续跑标成 blocked（TEC M2.2，对标 ZCode
#: ``blockedAfterConsecutiveRounds``）。达到阈值后驱动自动停手并落 durable
#: 相位 blocked，等人显式 resume —— 避免无人值守地空转烧 token。
BLOCKED_AFTER_CONSECUTIVE_ROUNDS = 3


@dataclass
class SessionTarget:
    """会话 → 目标的续跑绑定"""

    session_id: str
    goal_id: str
    phase: str = PHASE_ACTIVE
    consecutive_blocked: int = 0
    last_continued_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    @property
    def is_active(self) -> bool:
        return self.phase == PHASE_ACTIVE

    @property
    def is_terminal(self) -> bool:
        return self.phase == PHASE_COMPLETE

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "goal_id": self.goal_id,
            "phase": self.phase,
            "consecutive_blocked": self.consecutive_blocked,
            "last_continued_at": (
                self.last_continued_at.isoformat() if self.last_continued_at else None
            ),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
