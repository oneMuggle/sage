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

import hashlib
import uuid
from contextvars import ContextVar, Token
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

#: 闲时任务执行轮上下文。无人值守执行期间禁止递归创建定时/闲时/后台
#: 任务，避免配额绕过与无限派生（对标 ZCode ``assertNotOffPeakTurn``）。
#: 只暴露 ContextVar 原语；contextmanager 包装放在服务层（domain 保持零外部依赖）。
_OFF_PEAK_TURN: ContextVar[bool] = ContextVar(
    "off_peak_turn", default=False
)


def is_off_peak_turn() -> bool:
    """当前是否处于闲时任务执行轮。"""
    return bool(_OFF_PEAK_TURN.get())


def set_off_peak_turn() -> Token:
    """标记当前上下文为闲时执行轮，返回恢复 token。"""
    return _OFF_PEAK_TURN.set(True)


def reset_off_peak_turn(token: Token) -> None:
    """恢复执行轮标记。"""
    _OFF_PEAK_TURN.reset(token)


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

#: O12：失败分类取值。``permanent`` = 重试无意义（如凭证失效），
#: 直接终态；``dead_letter`` = 重试耗尽后的死信，可由 requeue 复活。
FAILURE_KIND_PERMANENT = "permanent"
FAILURE_KIND_DEAD_LETTER = "dead_letter"


def normalize_prompt(prompt: str) -> str:
    """去重比较用的 prompt 规范化：去首尾空白 + 折叠内部空白。"""
    return " ".join((prompt or "").split())


def compute_dedupe_key(session_id: str, prompt: str) -> str:
    """O11：内容去重键 —— sha256(会话 + 规范化 prompt)。

    只做空白归一，不折叠大小写（prompt 的语义对大小写敏感）。
    """
    material = f"{session_id}\n{normalize_prompt(prompt)}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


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
    #: v36：运行中认领租约（崩溃/卡死后由调度 tick 回收）。
    claimed_at: Optional[datetime] = None
    claim_owner: Optional[str] = None
    lease_expires_at: Optional[datetime] = None
    #: v36：单次执行预算（None = 不限制）。
    max_runtime_seconds: Optional[int] = None
    max_tokens: Optional[int] = None
    #: v42：内容去重键 ``sha256(session_id + "\\n" + 规范化 prompt)``。
    dedupe_key: Optional[str] = None
    #: v42：失败分类（``permanent`` / ``dead_letter`` / None）。
    failure_kind: Optional[str] = None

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
            "claimed_at": self.claimed_at.isoformat() if self.claimed_at else None,
            "claim_owner": self.claim_owner,
            "lease_expires_at": (
                self.lease_expires_at.isoformat()
                if self.lease_expires_at
                else None
            ),
            "max_runtime_seconds": self.max_runtime_seconds,
            "max_tokens": self.max_tokens,
            "dedupe_key": self.dedupe_key,
            "failure_kind": self.failure_kind,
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
            claimed_at=(
                datetime.fromisoformat(data["claimed_at"])
                if data.get("claimed_at")
                else None
            ),
            claim_owner=data.get("claim_owner"),
            lease_expires_at=(
                datetime.fromisoformat(data["lease_expires_at"])
                if data.get("lease_expires_at")
                else None
            ),
            max_runtime_seconds=(
                int(data["max_runtime_seconds"])
                if data.get("max_runtime_seconds") is not None
                else None
            ),
            max_tokens=(
                int(data["max_tokens"])
                if data.get("max_tokens") is not None
                else None
            ),
            dedupe_key=data.get("dedupe_key"),
            failure_kind=data.get("failure_kind"),
        )


def create_off_peak_task(
    session_id: str,
    title: str,
    prompt: str,
    idle_level_required: IdleLevel = IdleLevel.DEEP,
    resume_session: bool = False,
    max_retries: int = 3,
    priority: int = 0,
    max_runtime_seconds: Optional[int] = None,
    max_tokens: Optional[int] = None,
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
        max_runtime_seconds=max_runtime_seconds,
        max_tokens=max_tokens,
        dedupe_key=compute_dedupe_key(session_id, prompt),
    )


class OffPeakQueueFullError(RuntimeError):
    """会话排队任务数达到上限（原子检查后抛出）。"""


__all__ = [
    "OffPeakStatus",
    "OffPeakTask",
    "OffPeakQueueFullError",
    "create_off_peak_task",
    "compute_dedupe_key",
    "normalize_prompt",
    "is_off_peak_turn",
    "set_off_peak_turn",
    "reset_off_peak_turn",
    "MAX_QUEUED_PER_SESSION",
    "ALLOWED_SUBMIT_IDLE_LEVELS",
    "FAILURE_KIND_PERMANENT",
    "FAILURE_KIND_DEAD_LETTER",
]
