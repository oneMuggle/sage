"""研究项目阶段状态机 — 顺序推进与转换验证。"""

from __future__ import annotations

from datetime import datetime, timezone
<<<<<<< HEAD
from typing import Optional
=======
>>>>>>> origin/main

from backend.research_project.models import (
    PHASE_ORDER,
    PhaseRecord,
    PhaseStatus,
    ResearchPhase,
)


class InvalidPhaseTransition(Exception):  # noqa: N818
    """阶段转换不合法时抛出。"""


def validate_transition(current: ResearchPhase, target: ResearchPhase) -> None:
    """验证阶段转换是否合法（仅允许顺序前进一格）。"""
    try:
        current_idx = PHASE_ORDER.index(current)
        target_idx = PHASE_ORDER.index(target)
    except ValueError as exc:
        raise InvalidPhaseTransition(f"未知阶段: {exc}") from exc

    if target_idx != current_idx + 1:
        raise InvalidPhaseTransition(
            f"不允许从 {current.value} 跳到 {target.value}，"
            f"下一阶段应为 {PHASE_ORDER[current_idx + 1].value if current_idx + 1 < len(PHASE_ORDER) else '无'}"
        )


def build_next_phase_record(
    phase: ResearchPhase,
    completed: bool = False,
<<<<<<< HEAD
    completed_at: Optional[datetime] = None,
=======
    completed_at: datetime | None = None,
>>>>>>> origin/main
) -> PhaseRecord:
    """构建下一阶段记录。"""
    now = datetime.now(timezone.utc)  # noqa: UP017
    status = PhaseStatus.COMPLETED if completed else PhaseStatus.ACTIVE
    return PhaseRecord(
        phase=phase,
        status=status,
        entered_at=now,
        completed_at=completed_at if completed else None,
        artifacts=(),
    )
