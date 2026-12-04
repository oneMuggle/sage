"""模拟审稿：三个专业审稿 agent 的 prompt 与输出解析。

三个 agent 各自独立给出意见，编辑综合（synthesizer）在
``synthesizer.py`` 中实现。

- ``methodology_reviewer``：方法论合理性与可复现性
- ``domain_reviewer``：领域知识正确性与事实核对
- ``devils_advocate``：对抗性反驳测试，给出最强反驳论点及强度（1-5）

输出格式约定（写入 prompt 并按此解析）::

    SUMMARY: 一句话总体评价
    [CRITICAL] 标题 | 详情 | 修改建议 | 位置
    [MAJOR] 标题 | 详情 | 修改建议 | 位置

    devils_advocate 额外输出：
    REBUTTAL_STRENGTH: 4
"""

from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional, Tuple

from .models import (
    Finding,
    LLMCallable,
    ReviewerReport,
    ReviewerRole,
    Severity,
)

logger = logging.getLogger(__name__)

OUTPUT_SPEC = (
    "严格按以下格式输出，不要添加其他内容：\n"
    "SUMMARY: <一句话总体评价>\n"
    "[SEVERITY] 标题 | 详情 | 修改建议 | 位置\n"
    "SEVERITY 取值只能是 CRITICAL / MAJOR / MINOR / COMMENT。\n"
    "每条意见一行，没有意见则只输出 SUMMARY 行。"
)

REVIEWER_PROMPTS: Dict[ReviewerRole, str] = {
    ReviewerRole.METHODOLOGY: (
        "你是严谨的学术方法论审稿人。审查论文的方法设计、实验设置与可复现性。\n"
        "重点检查：方法是否有逻辑漏洞、对照组是否充分、参数与数据处理是否交代清楚、"
        "结论是否被实验设计支撑、是否存在数据泄露或评估指标错配。\n"
        "只提有实质意义的问题，不要泛泛而谈「建议润色」。\n\n"
        f"{OUTPUT_SPEC}\n\n"
        "论文内容：\n{paper_content}"
    ),
    ReviewerRole.DOMAIN: (
        "你是该研究领域的资深专家审稿人。审查论文的领域知识正确性与事实准确性。\n"
        "重点检查：术语使用是否准确、理论表述是否与主流文献一致、领域内的既有工作是否被"
        "正确引用与定位、结论是否符合该领域已知的规律、是否把他人工作表述为自身贡献。\n"
        "对每个事实性错误，给出正确的表述作为修改建议。\n\n"
        f"{OUTPUT_SPEC}\n\n"
        "论文内容：\n{paper_content}"
    ),
    ReviewerRole.DEVILS_ADVOCATE: (
        "你是对抗性审稿人（devil's advocate）。你的目标是找出能推翻本文核心结论的最强理由，"
        "而不是确认论文正确。\n"
        "重点攻击：核心主张的唯一性（是否已有人做过）、关键实验的可推广性、"
        "替代解释是否被排除、结论是否只是数据集或实现细节的产物。\n"
        "先给出你能构造的最强反驳论点。\n"
        "然后给出反驳强度（1=几乎无法反驳，5=可以完全推翻核心结论）：\n"
        "REBUTTAL_STRENGTH: <1-5>\n\n"
        f"{OUTPUT_SPEC}\n\n"
        "论文内容：\n{paper_content}"
    ),
}

FINDING_PATTERN = re.compile(
    r"^\s*\[(?P<severity>CRITICAL|MAJOR|MINOR|COMMENT)\]\s*(?P<body>.+)$",
    re.IGNORECASE,
)
SUMMARY_PATTERN = re.compile(r"^\s*SUMMARY\s*[:：]\s*(?P<body>.+)$", re.IGNORECASE)
REBUTTAL_PATTERN = re.compile(
    r"^\s*REBUTTAL_STRENGTH\s*[:：]\s*(?P<body>\d+)\s*$", re.IGNORECASE
)


def _severity_from(raw: str) -> Severity:
    normalized = raw.strip().upper()
    for severity in Severity:
        # name 为大写（CRITICAL/MINOR/...），value 为小写，无法与 upper 后的原文比较
        if severity.name == normalized:
            return severity
    return Severity.COMMENT


def parse_findings(text: str, role: ReviewerRole) -> Tuple[Finding, ...]:
    """从 LLM 输出解析意见列表。

    单行格式为 ``[SEVERITY] 标题 | 详情 | 修改建议 | 位置``，
    缺失的字段留空。
    """
    findings: List[Finding] = []
    for line in (text or "").splitlines():
        match = FINDING_PATTERN.match(line)
        if not match:
            continue
        parts = [p.strip() for p in match.group("body").split("|")]
        while len(parts) < 4:
            parts.append("")
        findings.append(
            Finding(
                role=role,
                severity=_severity_from(match.group("severity")),
                title=parts[0],
                detail=parts[1],
                suggestion=parts[2],
                location=parts[3],
            )
        )
    return tuple(findings)


def parse_summary(text: str) -> str:
    """解析 SUMMARY 行。"""
    for line in (text or "").splitlines():
        match = SUMMARY_PATTERN.match(line)
        if match:
            return match.group("body").strip()
    return ""


def parse_rebuttal_strength(text: str) -> int:
    """解析 REBUTTAL_STRENGTH 行，返回 1-5；未找到返回 0。"""
    for line in (text or "").splitlines():
        match = REBUTTAL_PATTERN.match(line)
        if match:
            value = int(match.group("body"))
            return max(1, min(5, value))
    return 0


async def run_reviewer(
    role: ReviewerRole,
    paper_content: str,
    llm_call: LLMCallable,
) -> ReviewerReport:
    """运行单个审稿 agent。

    LLM 调用失败时降级为「无法评审」的空报告，不中断整个面板。
    """
    template = REVIEWER_PROMPTS.get(role)
    if template is None:
        raise ValueError(f"未知审稿角色: {role}")

    prompt = template.format(paper_content=paper_content)
    try:
        raw = await llm_call(prompt)
    except Exception as exc:  # noqa: BLE001
        logger.warning("审稿 agent %s 调用失败: %s", role.value, exc)
        return ReviewerReport(role=role, summary=f"审稿 agent 调用失败: {exc}")

    findings = parse_findings(raw, role)
    strength = parse_rebuttal_strength(raw) if role == ReviewerRole.DEVILS_ADVOCATE else 0
    summary = parse_summary(raw)
    if not summary:
        summary = f"{role.value} 提出 {len(findings)} 条意见"

    return ReviewerReport(
        role=role,
        findings=findings,
        summary=summary,
        rebuttal_strength=strength,
    )


async def run_panel(
    paper_content: str,
    llm_call: LLMCallable,
    roles: Optional[List[ReviewerRole]] = None,
) -> List[ReviewerReport]:
    """运行完整审稿面板（3 个专业 agent）。

    ``editorial_synthesizer`` 不在此列，由 ``synthesizer.py`` 单独负责。
    """
    selected = roles or [
        ReviewerRole.METHODOLOGY,
        ReviewerRole.DOMAIN,
        ReviewerRole.DEVILS_ADVOCATE,
    ]
    return [await run_reviewer(role, paper_content, llm_call) for role in selected]


__all__ = [
    "FINDING_PATTERN",
    "OUTPUT_SPEC",
    "REBUTTAL_PATTERN",
    "REVIEWER_PROMPTS",
    "SUMMARY_PATTERN",
    "parse_findings",
    "parse_rebuttal_strength",
    "parse_summary",
    "run_panel",
    "run_reviewer",
]
