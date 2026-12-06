"""研究选题构思（Ideation）领域模型（冻结 dataclass，后续 agent/store/router 共用）。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional, Tuple


class UserIntent(str, Enum):
    """选题对话当前所处阶段。"""

    EXPLORING = "exploring"
    CONVERGING = "converging"
    BRIEF_READY = "brief_ready"


@dataclass(frozen=True)
class SeedLiterature:
    """RQ Brief 中的种子文献条目。

    M1 阶段由 LLM 生成"建议检索关键词"；P2-1 起 finalize 会对照 workspace
    内真实文献池做确定性核验：命中条目以真实 title/authors/year/url 替换并
    标注 ``is_verified=True``（附 ``verified_paper_key``/``verified_url``）。
    未命中保持原样、``is_verified=False``。
    """

    title: str
    authors: Tuple[str, ...]
    year: Optional[int]
    url: Optional[str]
    relevance_note: str
    is_verified: bool = False
    verified_paper_key: Optional[str] = None
    verified_url: Optional[str] = None


@dataclass(frozen=True)
class RQBrief:
    """Research Question Brief：选题对话收敛后的结构化产出。"""

    research_question: str
    hypotheses: Tuple[str, ...]
    key_concepts: Tuple[str, ...]
    method_hints: Tuple[str, ...]
    seed_literature: Tuple[SeedLiterature, ...]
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
    turns: Tuple[IdeationTurn, ...]
    brief: Optional[RQBrief]
    max_turns: int = 10
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017 — datetime.UTC 仅 Py3.11+
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017 — datetime.UTC 仅 Py3.11+
