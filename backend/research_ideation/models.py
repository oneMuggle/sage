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
<<<<<<< HEAD
    authors: Tuple[str, ...]
=======
    authors: tuple[str, ...]
>>>>>>> origin/main
    year: Optional[int]
    url: Optional[str]
    relevance_note: str
    is_verified: bool = False
    verified_paper_key: Optional[str] = None
    verified_url: Optional[str] = None


@dataclass(frozen=True)
class FalsificationPrediction:
    """可证伪性预测（"怎样才算被推翻"）。

    P2-3 起，finalize 生成的 RQ Brief 必须附带至少一条**可证伪性预测**：
    最小实验 + 观测指标 + 预期方向 + **具名 load-bearing 变量** + 负控。

    - ``expected_direction`` 取 ``increase`` / ``decrease`` / ``no_change``；
      LLM 也可能写中文近义词，判定时由 ``quality_gate`` 归一。
    - ``executed`` 为真表示该预测已实际执行，此时 ``observed_direction``
      必填；实测方向与预期相反即视为**已证伪**（唯一会阻塞的门禁项）。
    """

    minimal_experiment: str
    metric: str
    expected_direction: str
    load_bearing_variable: str
    negative_control: str
    executed: bool = False
    observed_direction: str = ""
    observed_note: str = ""


@dataclass(frozen=True)
class NaiveBaseline:
    """naive baseline 审计（"最朴素的版本是什么、为什么它已经不行"）。"""

    naive_approach: str
    why_insufficient: str


@dataclass(frozen=True)
class IdeaQualityAxis:
    """选题质量三轴之一（A 重要性/新颖性、B 可行性、C 可检验性）。

    ``score`` 取 1–5；``evidence`` 必须是**原文逐字片段**（门禁逐字核对，
    接不住就不算数）。
    """

    axis: str
    score: int
<<<<<<< HEAD
    evidence: Tuple[str, ...] = ()
=======
    evidence: tuple[str, ...] = ()
>>>>>>> origin/main
    rationale: str = ""


@dataclass(frozen=True)
class IdeaQuality:
    """选题质量评分。

    ``pairwise_wins`` / ``pairwise_losses`` 记录**成对盲评**结果——成对比较
    优先于绝对分（本项目其它门禁同此立场）。
    """

<<<<<<< HEAD
    axes: Tuple[IdeaQualityAxis, ...] = ()
=======
    axes: tuple[IdeaQualityAxis, ...] = ()
>>>>>>> origin/main
    pairwise_wins: int = 0
    pairwise_losses: int = 0


@dataclass(frozen=True)
class MethodLineageNode:
    """方法谱系节点（对标 IdeaSpark method_lineage 年龄带，检测「旧法重提」）。"""

    name: str
    age_years: Optional[int] = None
    #: retrieved（来自文献池）/ parametric（模型记忆）/ ""
    provenance: str = ""


@dataclass(frozen=True)
class UserDirectionDisposition:
    """用户方向处置：adopted（遵循）/ departed（偏离，必须给理由）/ n_a。"""

    verdict: str  # adopted | departed | n_a
    reason: str = ""


@dataclass(frozen=True)
class RQBrief:
    """Research Question Brief：选题对话收敛后的结构化产出。"""

    research_question: str
<<<<<<< HEAD
    hypotheses: Tuple[str, ...]
    key_concepts: Tuple[str, ...]
    method_hints: Tuple[str, ...]
    seed_literature: Tuple[SeedLiterature, ...]
    user_intent: str  # "exploratory" | "goal_oriented"
    # ── P2-3：可证伪性与选题质量（全部带默认值，旧会话回读兼容）──
    falsification_predictions: Tuple[FalsificationPrediction, ...] = ()
=======
    hypotheses: tuple[str, ...]
    key_concepts: tuple[str, ...]
    method_hints: tuple[str, ...]
    seed_literature: tuple[SeedLiterature, ...]
    user_intent: str  # "exploratory" | "goal_oriented"
    # ── P2-3：可证伪性与选题质量（全部带默认值，旧会话回读兼容）──
    falsification_predictions: tuple[FalsificationPrediction, ...] = ()
>>>>>>> origin/main
    naive_baseline: Optional[NaiveBaseline] = None
    idea_quality: Optional[IdeaQuality] = None
    # ── M2 P1-4：IdeaSpark 式契约（全默认值，旧会话回读兼容）──
    #: 瓶颈陈述：领域失败机制（只写问题不写解法，≥2 处 [cite:key] 支撑）。
    bottleneck_statement: str = ""
    method_lineage: Tuple[MethodLineageNode, ...] = ()
    #: 用户明示方向 / 排除方向：必须是会话原文的逐字摘录。
    user_direction: str = ""
    excluded_direction: str = ""
    user_direction_disposition: Optional[UserDirectionDisposition] = None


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
