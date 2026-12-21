"""模拟审稿：编辑综合决策。

把四个专业 agent 的报告综合为一份编辑决策 + 修订路线图。

决策有两层保障：
1. **确定性下限**（``derive_decision``）：由意见严重度推导，LLM 不可放宽；
   证据未绑定（``evidence_ok=False``）的意见按降一级的有效严重度参与推导，
   防止幻觉意见把可靠论文直接拉到 REJECT。
2. **LLM 判定**（``parse_decision``）：编辑可给出更严格但不能更宽松的决策

这样即使 LLM 判定漂移，也不会把存在 CRITICAL 缺陷的论文判为 accept。
"""

from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional, Tuple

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

logger = logging.getLogger(__name__)

# 证据未绑定的意见在确定性决策中的降级映射（每次降一级）
EVIDENCE_DOWNGRADE: Dict[Severity, Severity] = {
    Severity.CRITICAL: Severity.MAJOR,
    Severity.MAJOR: Severity.MINOR,
    Severity.MINOR: Severity.COMMENT,
    Severity.COMMENT: Severity.COMMENT,
}

# 宽松程度排序：数字越大越严格
DECISION_SEVERITY: Dict[ReviewDecision, int] = {
    ReviewDecision.ACCEPT: 0,
    ReviewDecision.MINOR: 1,
    ReviewDecision.MAJOR: 2,
    ReviewDecision.REJECT: 3,
}

# 反驳强度达到该阈值时，决策下限至少为 MAJOR
STRONG_REBUTTAL_THRESHOLD = 4

SYNTHESIZER_PROMPT = (
    "你是学术期刊的责任编辑。综合以下各位审稿人的意见，给出最终决定与修订路线图。\n"
    "综合时要处理审稿人之间的分歧：若某位 agent 误判，可在理由中说明并采纳多数意见。\n"
    "修订路线图按优先级排序，每条是可执行的具体动作（不是「加强讨论」这类空话）。\n\n"
    "严格按以下格式输出：\n"
    "DECISION: accept | minor | major | reject\n"
    "RATIONALE: 一到三句决策理由\n"
    "ROADMAP:\n"
    "1. 第一优先的修订动作\n"
    "2. 次优先的修订动作\n\n"
    "{reviews}\n\n"
    "论文标题：{paper_title}"
)

DECISION_PATTERN = re.compile(
    r"^\s*DECISION\s*[:：]\s*(?P<body>[A-Za-z]+)\s*$", re.IGNORECASE
)
RATIONALE_PATTERN = re.compile(r"^\s*RATIONALE\s*[:：]\s*(?P<body>.+)$", re.IGNORECASE)
ROADMAP_ITEM_PATTERN = re.compile(r"^\s*(?P<priority>\d+)[.、)]\s*(?P<body>.+)$")
ROADMAP_HEADER_PATTERN = re.compile(r"^\s*ROADMAP\s*[:：]\s*$", re.IGNORECASE)


def effective_severity(finding: Finding) -> Severity:
    """确定性决策使用的有效严重度：未绑定证据或无依据（grounding=none）降一级。"""
    if finding.evidence_ok and finding.grounding != "none":
        return finding.severity
    return EVIDENCE_DOWNGRADE[finding.severity]


def derive_decision(reports: List[ReviewerReport]) -> ReviewDecision:
    """由审稿意见推导决策下限（确定性，不依赖 LLM）。

    未绑定证据的意见按 :func:`effective_severity` 降级后参与推导。
    """
    findings = [f for report in reports for f in report.findings]
    severities = {effective_severity(f) for f in findings}

    strong_rebuttal = any(
        report.role == ReviewerRole.DEVILS_ADVOCATE
        and report.rebuttal_strength >= STRONG_REBUTTAL_THRESHOLD
        for report in reports
    )

    if Severity.CRITICAL in severities:
        return ReviewDecision.REJECT
    if Severity.MAJOR in severities or strong_rebuttal:
        return ReviewDecision.MAJOR
    if Severity.MINOR in severities:
        return ReviewDecision.MINOR
    return ReviewDecision.ACCEPT


def parse_decision(text: str) -> Optional[ReviewDecision]:
    """解析 DECISION 行。无法解析时返回 None。"""
    for line in (text or "").splitlines():
        match = DECISION_PATTERN.match(line)
        if not match:
            continue
        raw = match.group("body").strip().lower()
        for decision in ReviewDecision:
            if decision.value == raw:
                return decision
    return None


def parse_rationale(text: str) -> str:
    """解析 RATIONALE 行。"""
    for line in (text or "").splitlines():
        match = RATIONALE_PATTERN.match(line)
        if match:
            return match.group("body").strip()
    return ""


def parse_roadmap(text: str) -> Tuple[RoadmapItem, ...]:
    """解析 ROADMAP 段落。

    ROADMAP 标题之后，形如 ``1. 描述`` 的行被视为路线图条目，
    序号即优先级。
    """
    items: List[RoadmapItem] = []
    in_roadmap = False
    for line in (text or "").splitlines():
        if ROADMAP_HEADER_PATTERN.match(line):
            in_roadmap = True
            continue
        if not in_roadmap:
            continue
        match = ROADMAP_ITEM_PATTERN.match(line)
        if not match:
            if line.strip():
                in_roadmap = False
            continue
        items.append(
            RoadmapItem(
                priority=int(match.group("priority")),
                description=match.group("body").strip(),
            )
        )
    return tuple(sorted(items, key=lambda item: item.priority))


def clamp_decision(
    derived: ReviewDecision,
    proposed: Optional[ReviewDecision],
) -> ReviewDecision:
    """LLM 决策不得比确定性下限更宽松。

    更严格（更大的 severity 数字）则采纳 LLM 的判断。
    """
    if proposed is None:
        return derived
    if DECISION_SEVERITY[proposed] >= DECISION_SEVERITY[derived]:
        return proposed
    logger.info(
        "编辑决策被下调至确定性下限: %s -> %s",
        proposed.value,
        derived.value,
    )
    return derived


def format_reports_for_prompt(reports: List[ReviewerReport]) -> str:
    """把审稿报告格式化为 prompt 片段。"""
    blocks: List[str] = []
    for report in reports:
        lines = [f"## {report.role.value}"]
        if report.summary:
            lines.append(f"总体评价: {report.summary}")
        if report.rebuttal_strength:
            lines.append(f"反驳强度: {report.rebuttal_strength}/5")
        for finding in report.findings:
            location = f"（{finding.location}）" if finding.location else ""
            evidence_tag = "" if finding.evidence_ok else "（未绑定证据）"
            lines.append(
                f"- [{finding.severity.value}] {finding.title}{location}"
                f"{evidence_tag}: {finding.detail}"
            )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


async def synthesize(
    project_id: str,
    paper_title: str,
    reports: List[ReviewerReport],
    llm_call: Optional[LLMCallable] = None,
    strict: bool = False,
) -> PeerReviewReport:
    """综合审稿报告，产出编辑决策与修订路线图。

    Parameters
    ----------
    project_id
        项目 ID。
    paper_title
        论文标题。
    reports
        各专业 agent 的报告。
    llm_call
        LLM 调用。缺省时只用确定性规则推导决策，路线图为空。
    strict
        严格模式（校准路径用）：LLM 调用失败或输出缺少可解析 DECISION 时
        抛 ``RuntimeError``，不回退确定性推导（避免 LLM 故障被静默记为决策）。
    """
    derived = derive_decision(reports)

    if llm_call is None:
        return PeerReviewReport(
            project_id=project_id,
            paper_title=paper_title,
            decision=derived,
            rationale="未提供编辑 LLM，决策由意见严重度确定性推导",
            reviewer_reports=tuple(reports),
            roadmap=(),
        )

    prompt = SYNTHESIZER_PROMPT.format(
        reviews=format_reports_for_prompt(reports),
        paper_title=paper_title,
    )
    try:
        raw = await llm_call(prompt)
    except Exception as exc:  # noqa: BLE001
        if strict:
            raise RuntimeError(f"编辑综合调用失败: {exc}") from exc
        logger.warning("编辑综合调用失败，回退确定性决策: %s", exc)
        return PeerReviewReport(
            project_id=project_id,
            paper_title=paper_title,
            decision=derived,
            rationale=f"编辑综合调用失败，回退确定性决策: {exc}",
            reviewer_reports=tuple(reports),
            roadmap=(),
        )

    proposed = parse_decision(raw)
    if proposed is None and strict:
        raise RuntimeError("编辑综合输出缺少可解析的 DECISION 行")
    decision = clamp_decision(derived, proposed)
    rationale = parse_rationale(raw)
    if not rationale:
        rationale = f"编辑决策: {decision.value}"

    return PeerReviewReport(
        project_id=project_id,
        paper_title=paper_title,
        decision=decision,
        rationale=rationale,
        reviewer_reports=tuple(reports),
        roadmap=parse_roadmap(raw),
    )


__all__ = [
    "DECISION_PATTERN",
    "DECISION_SEVERITY",
    "EVIDENCE_DOWNGRADE",
    "RATIONALE_PATTERN",
    "ROADMAP_HEADER_PATTERN",
    "ROADMAP_ITEM_PATTERN",
    "STRONG_REBUTTAL_THRESHOLD",
    "SYNTHESIZER_PROMPT",
    "clamp_decision",
    "derive_decision",
    "effective_severity",
    "format_reports_for_prompt",
    "parse_decision",
    "parse_rationale",
    "parse_roadmap",
    "synthesize",
]
