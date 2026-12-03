"""研究方向项目的领域模型（冻结 dataclass，后续仓储/状态机/服务共用）。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional, Tuple


class OutputType(str, Enum):
    PAPER = "paper"
    PATENT = "patent"
    SOFTWARE_COPYRIGHT = "software_copyright"
    MULTI = "multi"


class ResearchPhase(str, Enum):
    TOPIC_SELECTION = "topic_selection"
    LITERATURE_REVIEW = "literature_review"
    PLANNING = "planning"
    IMPLEMENTATION = "implementation"
    WRITING = "writing"
    OUTPUT = "output"


class PhaseStatus(str, Enum):
    PENDING = "pending"
    ACTIVE = "active"
    COMPLETED = "completed"
    BLOCKED = "blocked"


PHASE_ORDER: Tuple[ResearchPhase, ...] = (
    ResearchPhase.TOPIC_SELECTION,
    ResearchPhase.LITERATURE_REVIEW,
    ResearchPhase.PLANNING,
    ResearchPhase.IMPLEMENTATION,
    ResearchPhase.WRITING,
    ResearchPhase.OUTPUT,
)


@dataclass(frozen=True)
class PhaseRecord:
    phase: ResearchPhase
    status: PhaseStatus
    entered_at: datetime
    completed_at: Optional[datetime]
    artifacts: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ResearchProject:
    id: uuid.UUID
    title: str
    output_type: OutputType
    current_phase: ResearchPhase
    workspace_id: Optional[str]
    phases: Tuple[PhaseRecord, ...]
    knowledge_scope: Optional[str] = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017 — datetime.UTC 仅 Py3.11+
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017 — datetime.UTC 仅 Py3.11+


@dataclass(frozen=True)
class Feasibility:
    """选题可行性评估，各维度取值为 high / medium / low。"""

    data_access: str
    compute: str
    expertise: str
    time: str


@dataclass(frozen=True)
class ResearchGap:
    description: str
    evidence_refs: Tuple[str, ...]
    theme: str


@dataclass(frozen=True)
class TopicCard:
    title: str
    research_question: str
    gap_evidence: Tuple[str, ...]
    matched_pattern: str
    feasibility: Feasibility
    closest_prior_art: Tuple[str, ...]
    risk_notes: str = ""
