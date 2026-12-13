"""后台作业（Job）域模型 —— JobRegistry 的数据契约。

对标 deepseek-harness ``JobRegistry``：把散落在各处的后台作业（后台子代理、
长跑脚本、闲时任务）统一成一种可注册、可查询、可取消的抽象，并按 owner
（会话）隔离。

设计要点：
- **owner 隔离**：每个 job 归属一个 owner（通常是 session_id），owner 维度
  独立计数，避免一个会话拖垮全局并发。
- **生命周期绑定**：owner 消失（会话关闭/删除）时，其在飞 job 随之中止，
  不会留下孤儿任务。
- **快照可观测**：``JobSnapshot`` 是只读视图，供 API / 通知层直接序列化。

本模块为纯数据定义，不含并发控制；并发与生命周期逻辑见
``backend/services/job_registry.py``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, Optional


class JobKind(str, Enum):
    """后台作业的来源类型。"""

    AGENT = "agent"
    BASH = "bash"
    SCRIPT = "script"
    OFF_PEAK = "off_peak"

    def __str__(self) -> str:
        """固定为枚举值（Python 3.11 起 mixin 枚举的 f-string 表现会变）。"""
        return self.value


class JobStatus(str, Enum):
    """后台作业状态。

    终态：COMPLETED / FAILED / KILLED / LOST（不可逆）。
    非终态：PENDING / RUNNING / STOPPING。

    ``STOPPING`` 表示已请求取消、等待执行体收敛；``LOST`` 表示进程重启
    后无法确认归属的遗留作业（显式终态，避免静默消失）。
    """

    PENDING = "pending"
    RUNNING = "running"
    STOPPING = "stopping"
    COMPLETED = "completed"
    FAILED = "failed"
    KILLED = "killed"
    LOST = "lost"

    def __str__(self) -> str:
        """固定为枚举值。"""
        return self.value

    @property
    def is_terminal(self) -> bool:
        """该状态是否为终态（不可逆）。"""
        return self in _TERMINAL_STATES


_TERMINAL_STATES = frozenset(
    {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.KILLED, JobStatus.LOST}
)


@dataclass(frozen=True)
class JobSpec:
    """作业的静态规格（创建后不可变）。"""

    kind: JobKind
    label: str
    owner_session_id: str
    metadata: Dict[str, Any] = field(default_factory=dict)
    #: 作业通道（J9）。``JOB_CHANNEL`` 表示参与「per-owner 串行 lane +
    #: 组预算」两道门；空串表示豁免——例如闲时任务，它本身由容量组（O10）
    #: 管控，在 JobRegistry 里只是"已经在跑"的视图。
    channel: str = ""


#: 后台作业通道名：参与 per-owner 串行 lane 与组预算的作业。
JOB_CHANNEL = "job"


__all__ = [
    "JOB_CHANNEL",
    "JobKind",
    "JobSnapshot",
    "JobSpec",
    "JobStatus",
]


@dataclass
class JobSnapshot:
    """作业的运行时快照（只读视图）。"""

    job_id: str
    kind: JobKind
    label: str
    owner_session_id: str
    status: JobStatus
    started_at: datetime
    elapsed_ms: int = 0
    result_summary: Optional[str] = None
    #: 距最近一次进度信号（输出 / 显式心跳）的秒数；终态或未知为 None。
    progress_age_s: Optional[float] = None
    #: 运行中且超过 ``job_registry.STALL_AFTER_SECONDS`` 无进度信号
    #: （进度式卡死检测；派生标志，不改变状态机）。
    stalled: bool = False
    #: 卡死细分：``no_progress``（活着但没进展）/ ``transport_dead``
    #: （作业绑定任务已消失）；非卡死为 None。
    stall_reason: Optional[str] = None
    #: 终态原因：``caller`` / ``teardown`` / ``timeout`` / ``normal`` /
    #: ``error`` / ``restart``。
    cause: Optional[str] = None
    #: 输出文件的字节偏移与是否发生过截断（lossy）。
    output_offset: int = 0
    output_lossy: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典（用于 JSON 响应）。"""
        return {
            "job_id": self.job_id,
            "kind": self.kind.value,
            "label": self.label,
            "owner_session_id": self.owner_session_id,
            "status": self.status.value,
            "started_at": self.started_at.isoformat(),
            "elapsed_ms": self.elapsed_ms,
            "result_summary": self.result_summary,
            "progress_age_s": self.progress_age_s,
            "stalled": self.stalled,
            "stall_reason": self.stall_reason,
            "cause": self.cause,
            "output_offset": self.output_offset,
            "output_lossy": self.output_lossy,
        }
