"""TEC L0 任务契约层 —— 统一 TaskState / TaskKind / TaskSpec。

这是 TEC（任务执行内核）的基础契约模块，为所有调度任务提供统一的
状态枚举、类型枚举和规格定义。

设计决策：
- TaskState 与 domain/autonomous_goals.py:GoalStatus 保持值一致（pending/
  running/completed/failed/cancelled），但语义更通用——不仅限于自治目标，
  而是覆盖 evolution / reminder / health_check 等所有 TEC 收编任务。
- TaskKind 标识任务的来源类型，用于调度和可观测层区分处理。
- TaskSpec 是任务的不可变规格（创建后不变），与运行时状态分离。

TEC M4.2: 统一 TaskState 枚举。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional


class TaskState(str, Enum):
    """TEC 统一任务状态。

    终态：COMPLETED / FAILED / CANCELLED（不可逆，SQL 层保证）。
    非终态：PENDING / RUNNING。
    """

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    def __str__(self) -> str:
        """固定为枚举值。

        Python 3.11 起 ``Enum.__format__`` 改用 ``__str__``，mixin 枚举
        （``str, Enum``）的 f-string 输出会变成 ``"TaskState.RUNNING"``。
        显式覆写使 3.8/3.10/3.11+ 的字符串表现一致。
        """
        return self.value

    @property
    def is_terminal(self) -> bool:
        """该状态是否为终态（不可逆）。"""
        return self in _TERMINAL_STATES


_TERMINAL_STATES = frozenset(
    {TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED}
)


class TaskKind(str, Enum):
    """TEC 任务来源类型。

    标识任务由哪个子系统产生，用于调度策略和可观测层区分。
    """

    GOAL = "goal"
    EVOLUTION = "evolution"
    REMINDER = "reminder"
    HEALTH_CHECK = "health_check"
    SCHEDULED = "scheduled"
    OFF_PEAK = "off_peak"
    # 编排闭环 M15 (2026-12-04): 聊天编排子任务（ChatDispatcher lane）。
    CHAT_SUBTASK = "chat_subtask"

    def __str__(self) -> str:
        """固定为枚举值（与 TaskState 一致，见其 __str__ 说明）。"""
        return self.value


@dataclass(frozen=True)
class TaskSpec:
    """TEC 任务规格（不可变）。

    描述任务的静态属性：类型、名称、预算、参数。与运行时状态分离。
    """

    kind: TaskKind
    name: str
    budget_tokens: Optional[int] = None
    budget_seconds: Optional[float] = None
    params: Dict[str, Any] = field(default_factory=dict)
    idempotency_key: Optional[str] = None


__all__ = [
    "TaskKind",
    "TaskSpec",
    "TaskState",
]
