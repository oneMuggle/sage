"""模拟审稿系统：领域模型。

四个审稿 agent 的输出结构、严重度分级、编辑决策与修订路线图。

参考 ARS v3.24.5 的多 agent 评审面板（methodology / domain / devil's advocate
+ editorial synthesizer），用 frozen dataclass 强约束输出结构，避免 LLM
自由文本导致的解析歧义。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, List, Optional, Tuple

from backend.research_pipeline.models import LLMCallable


class ReviewerRole(str, Enum):
    """审稿 agent 角色。"""

    METHODOLOGY = "methodology_reviewer"
    DOMAIN = "domain_reviewer"
    DEVILS_ADVOCATE = "devils_advocate"
    JOURNAL_FIT = "journal_fit_reviewer"
    EDITORIAL_SYNTHESIZER = "editorial_synthesizer"


class Severity(str, Enum):
    """问题严重度。"""

    CRITICAL = "critical"
    MAJOR = "major"
    MINOR = "minor"
    COMMENT = "comment"


class ReviewDecision(str, Enum):
    """编辑决策。

    与 ``research_pipeline.PipelineStage`` 的 REVIEW 阶段决策语义一致：
    ``accept`` 直通 FINALIZE，``minor``/``major`` 进入 REVISION，
    ``reject`` 终止流水线。
    """

    ACCEPT = "accept"
    MINOR = "minor"
    MAJOR = "major"
    REJECT = "reject"


SEVERITY_ORDER: Dict[Severity, int] = {
    Severity.CRITICAL: 0,
    Severity.MAJOR: 1,
    Severity.MINOR: 2,
    Severity.COMMENT: 3,
}


@dataclass(frozen=True)
class Finding:
    """单条审稿意见。

    ``evidence`` 为审稿人引用的稿件逐字片段，``evidence_ok`` 由确定性校验
    （:func:`reviewers.bind_findings`）写入：片段须真实存在于稿件，
    且其中的 ``[cite:key]`` 在提供护照文献池时必须全部可解析。

    ``grounding`` 为意见所依赖的依据类型（对标 ARS severity grounding）：
    ``""`` 未声明（按 evidence_ok 推导）/ ``"paper"`` 论文内证据 /
    ``"external"`` 外部规范（给出处）/ ``"none"`` 无依据（确定性降级）。
    """

    role: ReviewerRole
    severity: Severity
    title: str
    detail: str
    suggestion: str = ""
    location: str = ""
    evidence: str = ""
    evidence_ok: bool = True
    grounding: str = ""

    def to_dict(self) -> dict:
        return {
            "role": self.role.value,
            "severity": self.severity.value,
            "title": self.title,
            "detail": self.detail,
            "suggestion": self.suggestion,
            "location": self.location,
            "evidence": self.evidence,
            "evidence_ok": self.evidence_ok,
            "grounding": self.grounding,
        }


@dataclass(frozen=True)
class ReviewerReport:
    """单个审稿 agent 的报告。"""

    role: ReviewerRole
    findings: Tuple[Finding, ...] = ()
    summary: str = ""
    # 反驳强度 1-5，仅 devils_advocate 使用
    rebuttal_strength: int = 0
    #: LLM 调用失败/超时降级出的空报告标记（校准等严格路径据此判失败）。
    failed: bool = False

    @property
    def max_severity(self) -> Optional[Severity]:
        """本报告中最高严重度（无意见时返回 None）。"""
        if not self.findings:
            return None
        return min(self.findings, key=lambda f: SEVERITY_ORDER[f.severity]).severity

    @property
    def bound_count(self) -> int:
        """证据已绑定的意见数。"""
        return sum(1 for f in self.findings if f.evidence_ok)

    @property
    def unbound_count(self) -> int:
        """证据未绑定的意见数。"""
        return sum(1 for f in self.findings if not f.evidence_ok)

    def to_dict(self) -> dict:
        return {
            "role": self.role.value,
            "summary": self.summary,
            "rebuttal_strength": self.rebuttal_strength,
            "bound_count": self.bound_count,
            "unbound_count": self.unbound_count,
            "findings": [f.to_dict() for f in self.findings],
        }


@dataclass(frozen=True)
class RoadmapItem:
    """修订路线图条目。"""

    priority: int  # 1 = 最高优先级
    description: str

    def to_dict(self) -> dict:
        return {"priority": self.priority, "description": self.description}


@dataclass(frozen=True)
class PeerReviewReport:
    """完整的模拟审稿报告（4 agent 面板 + 编辑决策）。"""

    project_id: str
    paper_title: str
    decision: ReviewDecision
    rationale: str = ""
    reviewer_reports: Tuple[ReviewerReport, ...] = ()
    roadmap: Tuple[RoadmapItem, ...] = ()
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017

    @property
    def all_findings(self) -> List[Finding]:
        """按严重度排序的全部意见。"""
        findings: List[Finding] = []
        for report in self.reviewer_reports:
            findings.extend(report.findings)
        return sorted(findings, key=lambda f: SEVERITY_ORDER[f.severity])

    @property
    def critical_findings(self) -> List[Finding]:
        return [f for f in self.all_findings if f.severity == Severity.CRITICAL]

    def findings_by_severity(self, severity: Severity) -> List[Finding]:
        return [f for f in self.all_findings if f.severity == severity]

    def to_dict(self) -> dict:
        return {
            "project_id": self.project_id,
            "paper_title": self.paper_title,
            "decision": self.decision.value,
            "rationale": self.rationale,
            "roadmap": [r.to_dict() for r in self.roadmap],
            "reviewer_reports": [r.to_dict() for r in self.reviewer_reports],
            "created_at": self.created_at.isoformat(),
        }


__all__ = [
    "LLMCallable",
    "Finding",
    "PeerReviewReport",
    "ReviewDecision",
    "ReviewerReport",
    "ReviewerRole",
    "RoadmapItem",
    "SEVERITY_ORDER",
    "Severity",
]
