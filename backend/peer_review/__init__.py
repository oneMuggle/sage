"""模拟审稿系统（peer_review）。

四个 agent 的评审面板：方法论、领域知识、对抗性反驳 + 编辑综合决策。
"""

from .models import (
    Finding,
    LLMCallable,
    PeerReviewReport,
    ReviewDecision,
    ReviewerReport,
    ReviewerRole,
    RoadmapItem,
    Severity,
)
from .reviewers import (
    parse_findings,
    parse_rebuttal_strength,
    parse_summary,
    run_panel,
    run_reviewer,
)
from .synthesizer import (
    clamp_decision,
    derive_decision,
    parse_decision,
    parse_roadmap,
    synthesize,
)

__all__ = [
    "LLMCallable",
    "Finding",
    "PeerReviewReport",
    "ReviewDecision",
    "ReviewerReport",
    "ReviewerRole",
    "RoadmapItem",
    "Severity",
    "clamp_decision",
    "derive_decision",
    "parse_decision",
    "parse_findings",
    "parse_rebuttal_strength",
    "parse_roadmap",
    "parse_summary",
    "run_panel",
    "run_reviewer",
    "synthesize",
]
