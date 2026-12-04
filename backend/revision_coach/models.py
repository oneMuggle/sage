"""修订教练：领域模型。

苏格拉底式修订对话：教练不直接改稿，而是通过提问引导作者自己决定
如何回应审稿意见。硬性上限 2 轮修订（1 轮初修 + 1 轮重审修订），
与 ``research_pipeline`` 的 ``MAX_REVISION_ROUNDS`` 同源。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional, Tuple

from backend.research_pipeline.models import LLMCallable


class CoachStatus(str, Enum):
    """修订会话状态。"""

    ACTIVE = "active"
    ROUND_COMPLETED = "round_completed"
    MAX_ROUNDS_REACHED = "max_rounds_reached"
    CLOSED = "closed"


class TurnRole(str, Enum):
    """对话角色。"""

    COACH = "coach"
    USER = "user"


@dataclass(frozen=True)
class CoachTurn:
    """一轮对话。"""

    role: TurnRole
    content: str
    turn_number: int
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017

    def to_dict(self) -> dict:
        return {
            "role": self.role.value,
            "content": self.content,
            "turn_number": self.turn_number,
            "created_at": self.created_at.isoformat(),
        }


@dataclass(frozen=True)
class RevisionRound:
    """一轮修订。"""

    round_number: int
    started_at: datetime
    ended_at: Optional[datetime] = None
    addressed_titles: Tuple[str, ...] = ()
    delta_summary: str = ""
    # 本轮对话在 session.turns 中的区间：[start_turn_index, end_turn_index)
    start_turn_index: int = 0
    end_turn_index: Optional[int] = None

    @property
    def is_closed(self) -> bool:
        return self.ended_at is not None

    def to_dict(self) -> dict:
        return {
            "round_number": self.round_number,
            "started_at": self.started_at.isoformat(),
            "ended_at": self.ended_at.isoformat() if self.ended_at else None,
            "addressed_titles": list(self.addressed_titles),
            "delta_summary": self.delta_summary,
        }


@dataclass(frozen=True)
class RevisionSession:
    """一次修订会话的完整状态。"""

    id: str
    project_id: str
    paper_title: str = ""
    status: CoachStatus = CoachStatus.ACTIVE
    current_round: int = 1
    roadmap: Tuple[str, ...] = ()
    turns: Tuple[CoachTurn, ...] = ()
    rounds: Tuple[RevisionRound, ...] = ()
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017

    @property
    def open_round(self) -> Optional[RevisionRound]:
        """当前未结束的轮次。"""
        for round_ in reversed(self.rounds):
            if not round_.is_closed:
                return round_
        return None

    @property
    def turn_count(self) -> int:
        return len(self.turns)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "paper_title": self.paper_title,
            "status": self.status.value,
            "current_round": self.current_round,
            "roadmap": list(self.roadmap),
            "turns": [t.to_dict() for t in self.turns],
            "rounds": [r.to_dict() for r in self.rounds],
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


def make_session_id() -> str:
    """生成会话 ID。"""
    return str(uuid.uuid4())


__all__ = [
    "LLMCallable",
    "CoachStatus",
    "CoachTurn",
    "RevisionRound",
    "RevisionSession",
    "TurnRole",
    "make_session_id",
]
