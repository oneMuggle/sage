"""模拟审稿系统单元测试。"""

import pytest

from backend.peer_review.models import (
    SEVERITY_ORDER,
    Finding,
    ReviewDecision,
    ReviewerReport,
    ReviewerRole,
    Severity,
)
from backend.peer_review.reviewers import (
    parse_findings,
    parse_rebuttal_strength,
    parse_summary,
    run_panel,
    run_reviewer,
)
from backend.peer_review.synthesizer import (
    clamp_decision,
    derive_decision,
    parse_decision,
    parse_roadmap,
    synthesize,
)

PAPER = "本文提出方法 X。"

REVIEW_OUTPUT = (
    "SUMMARY: 总体可接受，但需补充对照实验\n"
    "[CRITICAL] 缺少对照组 | 未设置基线 | 增加基线实验 | 第3节\n"
    "[MAJOR] 缺少对照 | 细节 | 建议 | 第4节\n"
)


async def _echo(prompt):
    return REVIEW_OUTPUT


async def _boom(prompt):
    raise RuntimeError("llm down")


def _finding(severity, role=ReviewerRole.METHODOLOGY):
    return Finding(role=role, severity=severity, title="t", detail="d")


def test_parse_findings_full_format():
    findings = parse_findings(REVIEW_OUTPUT, ReviewerRole.METHODOLOGY)
    assert len(findings) == 2
    assert findings[0].severity == Severity.CRITICAL
    assert findings[0].title == "缺少对照组"
    assert findings[0].detail == "未设置基线"
    assert findings[0].suggestion == "增加基线实验"
    assert findings[0].location == "第3节"


def test_parse_findings_missing_fields():
    findings = parse_findings("[MINOR] 只有标题", ReviewerRole.DOMAIN)
    assert len(findings) == 1
    assert findings[0].severity == Severity.MINOR
    assert findings[0].title == "只有标题"
    assert findings[0].detail == ""


def test_parse_findings_ignores_non_matching_lines():
    assert parse_findings("随便一段话\nSUMMARY: x", ReviewerRole.DOMAIN) == ()


def test_parse_summary():
    assert parse_summary(REVIEW_OUTPUT) == "总体可接受，但需补充对照实验"
    assert parse_summary("no summary") == ""


def test_parse_rebuttal_strength():
    assert parse_rebuttal_strength("REBUTTAL_STRENGTH: 4") == 4
    assert parse_rebuttal_strength("REBUTTAL_STRENGTH: 9") == 5
    assert parse_rebuttal_strength("REBUTTAL_STRENGTH: 0") == 1
    assert parse_rebuttal_strength("none") == 0


async def test_run_reviewer_parses_output():
    report = await run_reviewer(ReviewerRole.METHODOLOGY, PAPER, _echo)
    assert report.role == ReviewerRole.METHODOLOGY
    assert len(report.findings) == 2
    assert report.summary == "总体可接受，但需补充对照实验"
    assert report.rebuttal_strength == 0


async def test_run_reviewer_degrades_on_llm_failure():
    report = await run_reviewer(ReviewerRole.DOMAIN, PAPER, _boom)
    assert report.findings == ()
    assert "调用失败" in report.summary


async def test_run_panel_default_roles():
    reports = await run_panel(PAPER, _echo)
    assert len(reports) == 3
    assert {r.role for r in reports} == {
        ReviewerRole.METHODOLOGY,
        ReviewerRole.DOMAIN,
        ReviewerRole.DEVILS_ADVOCATE,
    }


async def test_run_panel_with_subset():
    reports = await run_panel(PAPER, _echo, [ReviewerRole.DOMAIN])
    assert len(reports) == 1
    assert reports[0].role == ReviewerRole.DOMAIN


def test_derive_decision_from_severity():
    assert derive_decision([]) == ReviewDecision.ACCEPT
    assert (
        derive_decision(
            [ReviewerReport(ReviewerRole.METHODOLOGY, (_finding(Severity.MINOR),))]
        )
        == ReviewDecision.MINOR
    )
    assert (
        derive_decision(
            [ReviewerReport(ReviewerRole.METHODOLOGY, (_finding(Severity.MAJOR),))]
        )
        == ReviewDecision.MAJOR
    )
    assert (
        derive_decision(
            [ReviewerReport(ReviewerRole.METHODOLOGY, (_finding(Severity.CRITICAL),))]
        )
        == ReviewDecision.REJECT
    )


def test_derive_decision_strong_rebuttal():
    report = ReviewerReport(
        role=ReviewerRole.DEVILS_ADVOCATE,
        findings=(),
        rebuttal_strength=4,
    )
    assert derive_decision([report]) == ReviewDecision.MAJOR


def test_clamp_decision_never_more_lenient():
    derived = ReviewDecision.REJECT
    assert clamp_decision(derived, ReviewDecision.ACCEPT) == ReviewDecision.REJECT
    assert clamp_decision(derived, None) == ReviewDecision.REJECT
    assert clamp_decision(derived, ReviewDecision.REJECT) == ReviewDecision.REJECT


def test_clamp_decision_accepts_stricter():
    assert (
        clamp_decision(ReviewDecision.MINOR, ReviewDecision.REJECT)
        == ReviewDecision.REJECT
    )
    assert clamp_decision(ReviewDecision.MINOR, None) == ReviewDecision.MINOR


def test_parse_decision():
    assert parse_decision("DECISION: accept") == ReviewDecision.ACCEPT
    assert parse_decision("DECISION：MAJOR") == ReviewDecision.MAJOR
    assert parse_decision("nothing") is None


def test_parse_roadmap():
    text = "DECISION: major\nROADMAP:\n2. 第二项\n1. 第一项\n"
    items = parse_roadmap(text)
    assert len(items) == 2
    assert items[0].priority == 1
    assert items[0].description == "第一项"


async def test_synthesize_without_llm_is_deterministic():
    reports = [ReviewerReport(ReviewerRole.METHODOLOGY, (_finding(Severity.MAJOR),))]
    report = await synthesize("p1", "标题", reports)
    assert report.decision == ReviewDecision.MAJOR
    assert report.roadmap == ()
    assert "确定性" in report.rationale


async def test_synthesize_clamps_llm_drift():
    async def lenient(prompt):
        return "DECISION: accept\nRATIONALE: 觉得还行\nROADMAP:\n1. 小改\n"

    reports = [ReviewerReport(ReviewerRole.METHODOLOGY, (_finding(Severity.CRITICAL),))]
    report = await synthesize("p1", "标题", reports, llm_call=lenient)
    assert report.decision == ReviewDecision.REJECT
    assert report.rationale == "觉得还行"


async def test_synthesize_parses_roadmap():
    async def editor(prompt):
        return (
            "DECISION: major\nRATIONALE: 需大改\nROADMAP:\n1. 补充对照\n2. 改写讨论\n"
        )

    reports = [ReviewerReport(ReviewerRole.METHODOLOGY, (_finding(Severity.MAJOR),))]
    report = await synthesize("p1", "标题", reports, llm_call=editor)
    assert report.decision == ReviewDecision.MAJOR
    assert len(report.roadmap) == 2


async def test_synthesize_falls_back_on_llm_failure():
    reports = [ReviewerReport(ReviewerRole.METHODOLOGY, (_finding(Severity.MAJOR),))]
    report = await synthesize("p1", "标题", reports, llm_call=_boom)
    assert report.decision == ReviewDecision.MAJOR
    assert "回退" in report.rationale


async def test_report_aggregates_findings():
    reports = [
        ReviewerReport(ReviewerRole.METHODOLOGY, (_finding(Severity.MINOR),)),
        ReviewerReport(
            ReviewerRole.DOMAIN,
            (_finding(Severity.CRITICAL), _finding(Severity.MAJOR)),
        ),
    ]
    report = await synthesize("p1", "标题", reports)
    assert len(report.all_findings) == 3
    assert report.all_findings[0].severity == Severity.CRITICAL
    assert len(report.critical_findings) == 1
    assert len(report.findings_by_severity(Severity.MAJOR)) == 1


@pytest.mark.parametrize("severity", list(Severity))
def test_severity_ordering_covers_all(severity):
    assert severity in SEVERITY_ORDER
