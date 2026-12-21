"""写作质量纪律（纯函数检查器）测试。"""

from __future__ import annotations

import pytest

from backend.research_writing.quality_check import (
    WritingQualityIssue,
    check_writing_quality,
)

pytestmark = pytest.mark.unit


def _kinds(report) -> list:
    return [issue.kind for issue in report.issues]


def test_clean_text_produces_no_issues():
    text = "检索增强显著降低幻觉率 [cite:p1]。在 200 条样本上，该结论保持稳定 [cite:p2]。"
    report = check_writing_quality(text, requires_citations=True)
    assert report.issues == ()
    assert report.clean is True
    assert report.counts == {}
    assert report.citation_count == 2
    assert report.word_count > 0


def test_empty_text_is_clean():
    report = check_writing_quality("")
    assert report.clean is True
    assert report.issues == ()
    assert report.citation_count == 0
    assert report.word_count == 0


def test_throat_clearing_english_and_chinese():
    text = (
        "It is important to note that retrieval helps.\n\n"
        "值得注意的是，该方法仍有限制。"
    )
    report = check_writing_quality(text)
    kinds = _kinds(report)
    assert kinds.count("throat_clearing") == 2
    paragraphs = {issue.paragraph for issue in report.issues}
    assert paragraphs == {0, 1}
    for issue in report.issues:
        assert issue.severity == "advisory"
        assert issue.suggestion


def test_vague_term_aggregated_with_counts():
    text = "A comprehensive survey. Another comprehensive study. A robust method."
    report = check_writing_quality(text)
    vague = [issue for issue in report.issues if issue.kind == "vague_term"]
    assert len(vague) == 2
    by_term = {issue.snippet: issue for issue in vague}
    comprehensive = next(
        issue for snippet, issue in by_term.items() if "comprehensive" in snippet
    )
    assert "2" in comprehensive.snippet
    robust = next(issue for snippet, issue in by_term.items() if "robust" in snippet)
    assert "1" in robust.snippet


def test_paradigm_shift_is_exempt():
    report = check_writing_quality("This is a paradigm shift for the field.")
    assert "vague_term" not in _kinds(report)
    report2 = check_writing_quality("This paradigm is widely used.")
    assert "vague_term" in _kinds(report2)


def test_vague_term_paragraph_index_case_insensitive():
    text = "Clean opening.\n\nComprehensive analysis across datasets."
    report = check_writing_quality(text)
    vague = [issue for issue in report.issues if issue.kind == "vague_term"]
    assert len(vague) == 1
    assert vague[0].paragraph == 1


def test_chinese_vague_terms_aggregated():
    text = "全面提升性能。定量结果全面提升 12%。"
    report = check_writing_quality(text)
    vague = [issue for issue in report.issues if issue.kind == "vague_term"]
    assert len(vague) == 1
    assert "全面提升" in vague[0].snippet
    assert "2" in vague[0].snippet


def test_multi_kind_caps_are_independent():
    text = "值得注意的是，所有模型都会产生幻觉。" * 5
    report = check_writing_quality(
        text, requires_citations=True, max_issues_per_kind=2
    )
    kinds = _kinds(report)
    assert kinds.count("throat_clearing") == 2
    assert kinds.count("uncited_strong_claim") == 2


def test_meta_commentary_detected():
    text = "本节将讨论检索增强的核心机制。\n\nThis section will discuss the results."
    report = check_writing_quality(text)
    assert _kinds(report).count("meta_commentary") == 2


def test_uncited_strong_claim_requires_citation_section():
    text = "所有模型都会产生幻觉。"
    flagged = check_writing_quality(text, requires_citations=True)
    assert "uncited_strong_claim" in _kinds(flagged)
    not_flagged = check_writing_quality(text, requires_citations=False)
    assert "uncited_strong_claim" not in _kinds(not_flagged)


def test_strong_claim_with_citation_is_not_flagged():
    text = "所有模型都会产生幻觉 [cite:p1]。"
    report = check_writing_quality(text, requires_citations=True)
    assert "uncited_strong_claim" not in _kinds(report)


def test_max_issues_per_kind_caps_output():
    text = "。".join(["值得注意的是，句子"] * 15) + "。"
    report = check_writing_quality(text, max_issues_per_kind=3)
    assert _kinds(report).count("throat_clearing") == 3


def test_report_to_dict_shape():
    report = check_writing_quality("值得注意的是，这一结论仍有限制。")
    data = report.to_dict()
    assert data["clean"] is False
    assert data["counts"]["throat_clearing"] == 1
    issue = data["issues"][0]
    assert set(issue) == {
        "kind",
        "severity",
        "paragraph",
        "snippet",
        "suggestion",
    }


def test_issue_is_frozen_dataclass():
    with pytest.raises((AttributeError, TypeError)):
        WritingQualityIssue(  # type: ignore[misc]
            kind="throat_clearing",
            severity="advisory",
            paragraph=0,
            snippet="x",
            suggestion="y",
        ).kind = "hacked"


def test_material_gap_marker_flagged_as_advisory():
    text = "方法部分 [MATERIAL GAP: 缺少实验参数] 待补。"
    report = check_writing_quality(text, requires_citations=True)
    assert report.counts.get("material_gap") == 1
    issue = next(item for item in report.issues if item.kind == "material_gap")
    assert issue.severity == "advisory"
    assert "[MATERIAL GAP" in issue.snippet
    assert report.clean is False


def test_material_gap_with_punctuation_in_note_flagged():
    text = "方法 [MATERIAL GAP: 缺数据。请补充] 待补。"
    report = check_writing_quality(text)
    assert report.counts.get("material_gap") == 1


def test_overclaim_terms_flagged():
    report = check_writing_quality(
        "Our method proves the effect conclusively and is unprecedented."
    )
    kinds = {issue.kind for issue in report.issues}
    assert "overclaim" in kinds
    assert report.counts.get("overclaim", 0) >= 1


def test_em_dash_threshold():
    text = "甲—乙—丙—丁。"  # 3 次：不超过阈值
    assert check_writing_quality(text).counts.get("em_dash") is None
    text_more = "甲—乙—丙—丁—戊。"  # 4 次：提示
    assert check_writing_quality(text_more).counts.get("em_dash") == 1


def test_consistency_precision_and_hyphen_variants():
    text = "准确率 92% 与 92.0% 同时出现；state-of-the-art 与 state of the art 混用。"
    report = check_writing_quality(text)
    snippets = [
        issue.snippet for issue in report.issues if issue.kind == "consistency"
    ]
    assert any("92" in snippet for snippet in snippets)
    assert any("state-of-the-art" in snippet for snippet in snippets)


def test_consistency_distinguishes_percent_and_plain_numbers():
    report = check_writing_quality(
        "We evaluate 10 models. Accuracy improves by 10%."
    )
    assert report.counts.get("consistency") is None
