"""Off-Peak 闲时任务域模型。

用户或 LLM 提交"闲时执行"任务，任务排队等待 idle level 满足后自动 dispatch。
与 ScheduledTask（定时触发）、Goal（目标驱动）并列的第三种任务类型。

状态机::

    QUEUED ──(idle level 满足 + claim)──▶ RUNNING ──▶ COMPLETED
                                            │            │
                                            └──▶ FAILED  │
                                                         │
    QUEUED ──(用户取消)──▶ CANCELLED            RUNNING ──┘
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
<<<<<<< HEAD
from typing import FrozenSet, Optional
=======
from typing import Optional
>>>>>>> origin/main

from backend.domain.execution_conditions import IdleLevel
from backend.domain.time_utils import utc_now


class OffPeakStatus(str, Enum):
    """Off-Peak 任务状态。"""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    def __str__(self) -> str:
        return self.value

    @property
    def is_terminal(self) -> bool:
        return self in _TERMINAL_STATES


_TERMINAL_STATES = frozenset(
    {OffPeakStatus.COMPLETED, OffPeakStatus.FAILED, OffPeakStatus.CANCELLED}
)

#: 每个 owner session 同时 QUEUED 的闲时任务上限（防模型刷队列）。
#: 同时被 LLM 工具 (``EnqueueOffPeakTool``) 与 REST 端点 (``POST /off-peak/submit``)
#: 引用；改一处即双端生效。
MAX_QUEUED_PER_SESSION: int = 5

#: 提交端点允许的 ``idle_level`` 值。
#: ``"none"`` 被排除 —— 闲时任务的语义是"用户空闲时执行"，
#: 接受 ``none`` 会让任务在用户活跃时立即 claim，违背功能初衷。
<<<<<<< HEAD
ALLOWED_SUBMIT_IDLE_LEVELS: FrozenSet[str] = frozenset({"short", "deep"})
=======
ALLOWED_SUBMIT_IDLE_LEVELS: frozenset[str] = frozenset({"short", "deep"})
>>>>>>> origin/main


@dataclass
class OffPeakTask:
    """Off-Peak 闲时任务。

    Attributes:
        task_id: 唯一标识（UUID v4）。
        session_id: 创建任务的会话 ID。
        title: 任务标题（人类可读）。
        prompt: 要执行的 prompt 内容。
        status: 当前状态。
        idle_level_required: 需要的最低空闲等级。
        created_at: 创建时间（UTC）。
        started_at: 开始执行时间（UTC），None 表示尚未开始。
        completed_at: 完成时间（UTC），None 表示未完成。
        error: 失败原因，仅 FAILED 状态有值。
        resume_session: 是否恢复已有会话（True）还是新建会话（False）。
        retry_count: 已重试次数。
        max_retries: 最大重试次数。
        next_retry_at: 失败退避后可再次被 claim 的时间（None = 立即可领取）。
        result_session_id: 实际执行任务的会话 ID（非恢复模式下为新会话）。
    """

    task_id: str
    session_id: str
    title: str
    prompt: str
    status: OffPeakStatus
    idle_level_required: IdleLevel
    created_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    error: Optional[str] = None
    resume_session: bool = False
    retry_count: int = 0
    max_retries: int = 3
    #: 调度优先级（-10..10，越大越先；0 为默认）。
    priority: int = 0
    next_retry_at: Optional[datetime] = None
    result_session_id: Optional[str] = None

    def to_dict(self) -> dict:
        """转换为字典（用于 JSON 序列化）。"""
        return {
            "task_id": self.task_id,
            "session_id": self.session_id,
            "title": self.title,
            "prompt": self.prompt,
            "status": self.status.value,
            "idle_level_required": self.idle_level_required.value,
            "created_at": self.created_at.isoformat(),
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": (
                self.completed_at.isoformat() if self.completed_at else None
            ),
            "error": self.error,
            "resume_session": self.resume_session,
            "retry_count": self.retry_count,
            "max_retries": self.max_retries,
            "priority": self.priority,
            "next_retry_at": (
                self.next_retry_at.isoformat() if self.next_retry_at else None
            ),
            "result_session_id": self.result_session_id,
        }

    @classmethod
    def from_dict(cls, data: dict) -> OffPeakTask:
        """从字典创建。"""
        return cls(
            task_id=data["task_id"],
            session_id=data["session_id"],
            title=data["title"],
            prompt=data["prompt"],
            status=OffPeakStatus(data["status"]),
            idle_level_required=IdleLevel(data["idle_level_required"]),
            created_at=datetime.fromisoformat(data["created_at"]),
            started_at=(
                datetime.fromisoformat(data["started_at"])
                if data.get("started_at")
                else None
            ),
            completed_at=(
                datetime.fromisoformat(data["completed_at"])
                if data.get("completed_at")
                else None
            ),
            error=data.get("error"),
            resume_session=data.get("resume_session", False),
            retry_count=data.get("retry_count", 0),
            max_retries=data.get("max_retries", 3),
            priority=int(data.get("priority", 0) or 0),
            next_retry_at=(
                datetime.fromisoformat(data["next_retry_at"])
                if data.get("next_retry_at")
                else None
            ),
            result_session_id=data.get("result_session_id"),
        )


def create_off_peak_task(
    session_id: str,
    title: str,
    prompt: str,
    idle_level_required: IdleLevel = IdleLevel.DEEP,
    resume_session: bool = False,
    max_retries: int = 3,
    priority: int = 0,
) -> OffPeakTask:
    """创建新的 Off-Peak 任务。"""
    return OffPeakTask(
        task_id=str(uuid.uuid4()),
        session_id=session_id,
        title=title,
        prompt=prompt,
        status=OffPeakStatus.QUEUED,
        idle_level_required=idle_level_required,
        created_at=utc_now(),
        resume_session=resume_session,
        max_retries=max_retries,
        priority=int(priority),
    )


__all__ = [
    "OffPeakStatus",
    "OffPeakTask",
    "create_off_peak_task",
    "MAX_QUEUED_PER_SESSION",
    "ALLOWED_SUBMIT_IDLE_LEVELS",
]
