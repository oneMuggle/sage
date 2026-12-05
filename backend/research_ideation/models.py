"""研究选题构思（Ideation）领域模型（冻结 dataclass，后续 agent/store/router 共用）。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
<<<<<<< HEAD
from typing import Optional, Tuple
=======
from typing import Optional
>>>>>>> origin/main


class UserIntent(str, Enum):
    """选题对话当前所处阶段。"""

    EXPLORING = "exploring"
    CONVERGING = "converging"
    BRIEF_READY = "brief_ready"


@dataclass(frozen=True)
class SeedLiterature:
    """RQ Brief 中的种子文献条目。

    M1 阶段由 LLM 生成"建议检索关键词"，不保证为真实文献；
    后续 M2 接入真实文献流水线后会标注 is_verified 字段。
    """

    title: str
<<<<<<< HEAD
    authors: Tuple[str, ...]
=======
    authors: tuple[str, ...]
>>>>>>> origin/main
    year: Optional[int]
    url: Optional[str]
    relevance_note: str


@dataclass(frozen=True)
class RQBrief:
    """Research Question Brief：选题对话收敛后的结构化产出。"""

    research_question: str
<<<<<<< HEAD
    hypotheses: Tuple[str, ...]
    key_concepts: Tuple[str, ...]
    method_hints: Tuple[str, ...]
    seed_literature: Tuple[SeedLiterature, ...]
=======
    hypotheses: tuple[str, ...]
    key_concepts: tuple[str, ...]
    method_hints: tuple[str, ...]
    seed_literature: tuple[SeedLiterature, ...]
>>>>>>> origin/main
    user_intent: str  # "exploratory" | "goal_oriented"


@dataclass(frozen=True)
class IdeationTurn:
    """苏格拉底式对话中的单轮（user 或 agent）。"""

    role: str  # "user" | "agent"
    content: str
    turn_number: int
    detected_intent: Optional[str] = None  # 仅当该轮触发意图检测时填写


@dataclass(frozen=True)
class IdeationSession:
    """一次完整的选题构思对话会话。"""

    id: uuid.UUID
    workspace_id: Optional[str]
    status: UserIntent
    initial_direction: str
<<<<<<< HEAD
    turns: Tuple[IdeationTurn, ...]
=======
    turns: tuple[IdeationTurn, ...]
>>>>>>> origin/main
    brief: Optional[RQBrief]
    max_turns: int = 10
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017 — datetime.UTC 仅 Py3.11+
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017 — datetime.UTC 仅 Py3.11+
