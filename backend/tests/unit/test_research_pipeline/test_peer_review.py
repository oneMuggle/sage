"""模拟审稿系统单元测试。"""

import asyncio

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
    DEFAULT_PANEL_ROLES,
    UNSPECIFIED_VENUE,
    bind_findings,
    parse_findings,
    parse_rebuttal_strength,
    parse_summary,
    run_panel,
    run_reviewer,
)
from backend.peer_review.synthesizer import (
    clamp_decision,
    derive_decision,
    effective_severity,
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
    assert len(reports) == 4
    assert {r.role for r in reports} == set(DEFAULT_PANEL_ROLES)
    assert ReviewerRole.JOURNAL_FIT in {r.role for r in reports}


async def test_journal_fit_prompt_includes_venue_or_default():
    seen = []

    async def recording(prompt: str) -> str:
        seen.append(prompt)
        return "SUMMARY: 契合度可接受"

    report = await run_reviewer(ReviewerRole.JOURNAL_FIT, PAPER, recording)
    assert report.role == ReviewerRole.JOURNAL_FIT
    assert "目标期刊/会议" in seen[0]
    assert UNSPECIFIED_VENUE in seen[0]

    seen.clear()
    await run_reviewer(
        ReviewerRole.JOURNAL_FIT,
        PAPER,
        recording,
        venue="Nature Machine Intelligence",
    )
    assert "Nature Machine Intelligence" in seen[0]

    seen.clear()
    await run_panel(PAPER, recording, [ReviewerRole.JOURNAL_FIT], venue="NeurIPS")
    assert "NeurIPS" in seen[0]
    # 非 Journal-Fit 角色 prompt 不含 venue 段
    seen.clear()
    await run_panel(PAPER, recording, [ReviewerRole.METHODOLOGY], venue="NeurIPS")
    assert "NeurIPS" not in seen[0]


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


# ── P1-2：并行互盲 + 证据绑定 ──────────────────────────────────────────────

EVIDENCE_PAPER = "实验设置：我们在三个数据集上对比基线方法。结果见表2，准确率提升3.1%。"


def _evidence_finding(
    severity=Severity.MAJOR,
    role=ReviewerRole.METHODOLOGY,
    evidence="",
    detail="d",
    evidence_ok=True,
):
    return Finding(
        role=role,
        severity=severity,
        title="t",
        detail=detail,
        evidence=evidence,
        evidence_ok=evidence_ok,
    )


def test_parse_findings_captures_evidence_field():
    findings = parse_findings(
        "[MAJOR] 标题 | 详情 | 建议 | 位置 | 稿件中的逐字证据\n",
        ReviewerRole.DOMAIN,
    )
    assert findings[0].evidence == "稿件中的逐字证据"


def test_bind_findings_marks_quote_present():
    findings = bind_findings(
        [_evidence_finding(evidence="三个数据集上对比基线方法")], EVIDENCE_PAPER
    )
    assert findings[0].evidence_ok is True


def test_bind_findings_whitespace_insensitive():
    findings = bind_findings(
        [_evidence_finding(evidence="准确率提升3.1%")],
        "结果见表2，  准确率提升3.1%。",
    )
    assert findings[0].evidence_ok is True


def test_bind_findings_quote_not_in_paper_is_unbound():
    findings = bind_findings([_evidence_finding(evidence="不存在的句子")], EVIDENCE_PAPER)
    assert findings[0].evidence_ok is False


def test_bind_findings_empty_evidence_is_unbound():
    findings = bind_findings([_evidence_finding()], EVIDENCE_PAPER)
    assert findings[0].evidence_ok is False


def test_bind_findings_unknown_cite_key_is_unbound():
    findings = bind_findings(
        [_evidence_finding(evidence="准确率提升3.1%", detail="见 [cite:ghost]")],
        EVIDENCE_PAPER,
        paper_keys=["p1"],
    )
    assert findings[0].evidence_ok is False


def test_bind_findings_known_cite_key_passes():
    findings = bind_findings(
        [_evidence_finding(evidence="准确率提升3.1%", detail="见 [cite:p1]")],
        EVIDENCE_PAPER,
        paper_keys=["p1"],
    )
    assert findings[0].evidence_ok is True


def test_report_counts_bound_and_unbound():
    report = ReviewerReport(
        role=ReviewerRole.METHODOLOGY,
        findings=(
            _evidence_finding(evidence="准确率提升3.1%"),
            _evidence_finding(evidence_ok=False),
        ),
    )
    assert report.bound_count == 1
    assert report.unbound_count == 1
    data = report.to_dict()
    assert data["bound_count"] == 1
    assert data["unbound_count"] == 1


def test_effective_severity_downgrades_unbound():
    assert (
        effective_severity(_evidence_finding(Severity.CRITICAL, evidence_ok=False))
        == Severity.MAJOR
    )
    assert (
        effective_severity(_evidence_finding(Severity.CRITICAL, evidence_ok=True))
        == Severity.CRITICAL
    )


def test_derive_decision_unbound_critical_is_not_reject():
    report = ReviewerReport(
        role=ReviewerRole.METHODOLOGY,
        findings=(_evidence_finding(Severity.CRITICAL, evidence_ok=False),),
    )
    assert derive_decision([report]) == ReviewDecision.MAJOR


def test_derive_decision_bound_critical_still_rejects():
    report = ReviewerReport(
        role=ReviewerRole.METHODOLOGY,
        findings=(_evidence_finding(Severity.CRITICAL, evidence_ok=True),),
    )
    assert derive_decision([report]) == ReviewDecision.REJECT


class _ConcurrencyProbe:
    """统计 LLM 并发峰值并记录 prompt。"""

    def __init__(self, delay: float = 0.02) -> None:
        self.active = 0
        self.max_active = 0
        self.prompts = []
        self.delay = delay

    async def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        await asyncio.sleep(self.delay)
        self.active -= 1
        return (
            "SUMMARY: 总体可接受\n"
            "[MAJOR] 缺少对照 | 未说明对照设置 | 补充对照 | 第3节 | "
            "三个数据集上对比基线方法\n"
        )


async def test_run_panel_reviewers_run_concurrently():
    probe = _ConcurrencyProbe()
    reports = await run_panel(EVIDENCE_PAPER, probe)
    assert len(reports) == 4
    assert probe.max_active == 4


async def test_run_panel_reviewers_are_mutually_blind():
    seen = []

    async def recording(prompt: str) -> str:
        seen.append(prompt)
        return f"SUMMARY: 审稿意见-{len(seen)}"

    await run_panel(EVIDENCE_PAPER, recording)
    assert len(seen) == 4
    for prompt in seen:
        assert EVIDENCE_PAPER in prompt
        # 不得出现其他审稿人的输出
        assert "审稿意见-" not in prompt


async def test_run_panel_timeout_degrades_each_reviewer():
    async def slow(prompt: str) -> str:
        await asyncio.sleep(10)
        return "SUMMARY: late"

    reports = await run_panel(EVIDENCE_PAPER, slow, per_reviewer_timeout=0.05)
    assert len(reports) == 4
    assert all("超时" in r.summary for r in reports)


async def test_run_reviewer_binds_evidence_from_parsed_output():
    async def evidenced(prompt: str) -> str:
        return (
            "SUMMARY: ok\n"
            "[MAJOR] 缺少对照 | 未说明对照设置 | 补充对照 | 第3节 | "
            "三个数据集上对比基线方法\n"
        )

    report = await run_reviewer(ReviewerRole.METHODOLOGY, EVIDENCE_PAPER, evidenced)
    assert report.findings[0].evidence_ok is True
    assert report.bound_count == 1


def test_parse_findings_grounding_column():
    text = (
        "[MAJOR] 缺对照 | 详情 | 建议 | 位置 | 证据一 | 论文\n"
        "[MAJOR] 引文错误 | 详情 | 建议 | 位置 | 证据二 | 外部规范:APA 7.0\n"
        "[MINOR] 格式 | 详情 | 建议 | 位置 | 证据三 | 外部规范\n"
        "[COMMENT] 文风 | 详情 | 建议 | 位置 | 证据四 | 无\n"
        "[COMMENT] 旧格式 | 详情 | 建议 | 位置 | 证据五\n"
    )
    findings = parse_findings(text, ReviewerRole.METHODOLOGY)
    assert [f.grounding for f in findings] == [
        "paper",
        "external",
        "none",
        "none",
        "",
    ]


def test_bind_findings_derives_grounding_when_undeclared():
    findings = (
        Finding(
            role=ReviewerRole.METHODOLOGY,
            severity=Severity.MAJOR,
            title="t",
            detail="d",
            evidence=PAPER,
        ),
        Finding(
            role=ReviewerRole.METHODOLOGY,
            severity=Severity.MAJOR,
            title="t",
            detail="d",
            evidence="稿件中不存在的证据",
        ),
        Finding(
            role=ReviewerRole.METHODOLOGY,
            severity=Severity.MINOR,
            title="t",
            detail="d",
            evidence="稿件中不存在的证据",
            grounding="external",
        ),
    )
    bound = bind_findings(findings, PAPER)
    assert [f.grounding for f in bound] == ["paper", "none", "external"]
    assert [f.evidence_ok for f in bound] == [True, False, False]


def test_effective_severity_downgrades_ungrounded_finding():
    grounded = Finding(
        role=ReviewerRole.METHODOLOGY,
        severity=Severity.CRITICAL,
        title="t",
        detail="d",
        evidence=PAPER,
        grounding="paper",
    )
    ungrounded = Finding(
        role=ReviewerRole.METHODOLOGY,
        severity=Severity.CRITICAL,
        title="t",
        detail="d",
        evidence=PAPER,
        evidence_ok=True,
        grounding="none",
    )
    assert effective_severity(grounded) == Severity.CRITICAL
    assert effective_severity(ungrounded) == Severity.MAJOR


def test_bind_findings_declared_paper_with_bad_evidence_becomes_none():
    finding = Finding(
        role=ReviewerRole.METHODOLOGY,
        severity=Severity.MAJOR,
        title="t",
        detail="d",
        evidence="稿件中不存在的证据",
        grounding="paper",
    )
    bound = bind_findings((finding,), PAPER)
    assert bound[0].evidence_ok is False
    assert bound[0].grounding == "none"


def test_finding_dto_preserves_grounding():
    from backend.peer_review.router import FindingDTO

    finding = Finding(
        role=ReviewerRole.METHODOLOGY,
        severity=Severity.MAJOR,
        title="t",
        detail="d",
        grounding="none",
    )
    dto = FindingDTO(**finding.to_dict())
    assert dto.grounding == "none"
