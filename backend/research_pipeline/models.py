"""科研流水线统一状态机：领域模型。

贯穿 ideation → literature → planning → writing → integrity → review → revision → finalize
全链路的阶段状态与 checkpoint 记录。

设计参考：ARS v3.24.5 的 10 阶段流水线（academic-pipeline/SKILL.md）。
与现有 ``research_project/models.py`` 的 ``ResearchPhase`` 独立共存，通过
``project_id`` 关联；本模块面向「论文写作到发表」链路，``ResearchPhase``
面向「研究方向」粗粒度管理。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Awaitable, Callable, Optional, Tuple

# LLM 调用约定：接受 prompt 字符串，异步返回原始文本。
# ``peer_review`` 与 ``revision_coach`` 共用此签名。
LLMCallable = Callable[[str], Awaitable[str]]


class PipelineStage(str, Enum):
    """科研流水线阶段（9 阶段）。"""

    IDEATION = "ideation"
    LITERATURE = "literature"
    PLANNING = "planning"
    WRITING = "writing"
    PRE_INTEGRITY = "pre_integrity"
    REVIEW = "review"
    REVISION = "revision"
    POST_INTEGRITY = "post_integrity"
    FINALIZE = "finalize"


PIPELINE_STAGE_ORDER: Tuple[PipelineStage, ...] = (
    PipelineStage.IDEATION,
    PipelineStage.LITERATURE,
    PipelineStage.PLANNING,
    PipelineStage.WRITING,
    PipelineStage.PRE_INTEGRITY,
    PipelineStage.REVIEW,
    PipelineStage.REVISION,
    PipelineStage.POST_INTEGRITY,
    PipelineStage.FINALIZE,
)


class CheckpointStatus(str, Enum):
    """checkpoint 状态。"""

    PENDING = "pending"
    CONFIRMED = "confirmed"
    SKIPPED = "skipped"


class PipelineStatus(str, Enum):
    """流水线整体状态。"""

    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True)
class CheckpointRecord:
    """阶段完成时的 checkpoint 记录。

    每个阶段结束时创建 PENDING checkpoint，用户确认后改为 CONFIRMED；
    完整性检查失败可标 FAILED（不回 CONFIRMED，需回退到上一写作阶段）。
    """

    id: str
    project_id: str
    stage: PipelineStage
    status: CheckpointStatus
    created_at: datetime
    confirmed_at: Optional[datetime]
    user_decision: Optional[str]
    revision_round: int = 0
    note: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "stage": self.stage.value,
            "status": self.status.value,
            "created_at": self.created_at.isoformat(),
            "confirmed_at": self.confirmed_at.isoformat() if self.confirmed_at else None,
            "user_decision": self.user_decision,
            "revision_round": self.revision_round,
            "note": self.note,
        }


@dataclass(frozen=True)
class PipelineState:
    """某项目当前的流水线状态快照。"""

    project_id: str
    current_stage: PipelineStage
    status: PipelineStatus
    revision_round: int
    checkpoints: Tuple[CheckpointRecord, ...]
    # 修订轮次上限（可配，1–5）；字面量默认与 pipeline_state_machine.MAX_REVISION_ROUNDS 同源
    # （模型层不反向依赖状态机，兼容性由测试断言保证）。
    max_revision_rounds: int = 2
    # 信任模式（自适应 checkpoint）：非强制阶段推进时自动确认；连续自动次数达
    # AUTO_ADVANCE_AWARENESS_GUARD 后插回一次显式确认（ARS awareness guard）。
    auto_advance: bool = False
    auto_advance_streak: int = 0
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017

    def to_dict(self) -> dict:
        return {
            "project_id": self.project_id,
            "current_stage": self.current_stage.value,
            "status": self.status.value,
            "revision_round": self.revision_round,
            "max_revision_rounds": self.max_revision_rounds,
            "auto_advance": self.auto_advance,
            "auto_advance_streak": self.auto_advance_streak,
            "checkpoints": [cp.to_dict() for cp in self.checkpoints],
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


def make_checkpoint_id(project_id: str, stage: PipelineStage) -> str:
    """生成 checkpoint ID（``{project_id}:{stage}:{uuid4[:8]}``）。"""
    suffix = uuid.uuid4().hex[:8]
    return f"{project_id}:{stage.value}:{suffix}"


__all__ = [
    "LLMCallable",
    "CheckpointRecord",
    "CheckpointStatus",
    "PIPELINE_STAGE_ORDER",
    "PipelineStage",
    "PipelineState",
    "PipelineStatus",
    "make_checkpoint_id",
]
