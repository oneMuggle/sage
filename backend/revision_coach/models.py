"""修订教练：领域模型。

苏格拉底式修订对话：教练不直接改稿，而是通过提问引导作者自己决定
如何回应审稿意见。轮次上限可配（会话级 ``max_rounds``，1–5，默认
``MAX_REVISION_ROUNDS`` = 2，与 ``research_pipeline`` 同源）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional, Tuple

from backend.research_pipeline.models import LLMCallable
from backend.research_pipeline.pipeline_state_machine import MAX_REVISION_ROUNDS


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


class CoachError(Exception):  # noqa: N818
    """修订教练操作失败时抛出。

    定义在 models 层以便 ``coach`` 与 ``patches`` 共用，避免循环导入；
    ``coach.CoachError`` 仍可通过 re-import 访问。
    """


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
class RevisionPatch:
    """一条作者提出的修订补丁（P1-3）。

    ``old_text`` 为稿件中的原文片段（应用时须唯一命中），``new_text`` 为
    替换后的文本。补丁只由作者提出（苏格拉底契约：教练不代写）。
    """

    id: str
    round_number: int
    roadmap_item: str = ""
    old_text: str = ""
    new_text: str = ""
    rationale: str = ""
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017
    applied_at: Optional[datetime] = None

    @property
    def is_applied(self) -> bool:
        return self.applied_at is not None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "round_number": self.round_number,
            "roadmap_item": self.roadmap_item,
            "old_text": self.old_text,
            "new_text": self.new_text,
            "rationale": self.rationale,
            "applied": self.is_applied,
            "created_at": self.created_at.isoformat(),
            "applied_at": self.applied_at.isoformat() if self.applied_at else None,
        }


@dataclass(frozen=True)
class RevisionSession:
    """一次修订会话的完整状态。"""

    id: str
    project_id: str
    paper_title: str = ""
    status: CoachStatus = CoachStatus.ACTIVE
    current_round: int = 1
    max_rounds: int = MAX_REVISION_ROUNDS
    roadmap: Tuple[str, ...] = ()
    turns: Tuple[CoachTurn, ...] = ()
    rounds: Tuple[RevisionRound, ...] = ()
    patches: Tuple[RevisionPatch, ...] = ()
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
            "max_rounds": self.max_rounds,
            "roadmap": list(self.roadmap),
            "turns": [t.to_dict() for t in self.turns],
            "rounds": [r.to_dict() for r in self.rounds],
            "patches": [p.to_dict() for p in self.patches],
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }


def make_session_id() -> str:
    """生成会话 ID。"""
    return str(uuid.uuid4())


def make_patch_id() -> str:
    """生成补丁 ID。"""
    return uuid.uuid4().hex


__all__ = [
    "LLMCallable",
    "CoachError",
    "CoachStatus",
    "CoachTurn",
    "RevisionPatch",
    "RevisionRound",
    "RevisionSession",
    "TurnRole",
    "make_patch_id",
    "make_session_id",
]
