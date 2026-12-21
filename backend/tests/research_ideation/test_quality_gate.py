"""选题质量门禁（P2-3）单测：结构检查 / 重言式负控 / 证伪判定 / 三轴接地。"""

import pytest

from backend.research_ideation.models import (
    FalsificationPrediction,
    IdeaQuality,
    IdeaQualityAxis,
    IdeationTurn,
    MethodLineageNode,
    NaiveBaseline,
    RQBrief,
    UserDirectionDisposition,
)
from backend.research_ideation.quality_gate import (
    build_source_text,
    check_bottleneck,
    check_falsification,
    check_idea_quality,
    check_method_lineage,
    check_naive_baseline,
    check_user_direction,
    evaluate_brief_quality,
    falsification_structure_check,
)


def _brief(**overrides) -> RQBrief:
    base = {
        "research_question": "检索增强能否降低长文本问答的幻觉率？",
        "hypotheses": ("接入检索增强后幻觉率下降",),
        "key_concepts": ("检索增强", "幻觉率"),
        "method_hints": ("对照实验",),
        "seed_literature": (),
        "user_intent": "goal_oriented",
        "bottleneck_statement": "长文本下检索召回噪声大 [cite:p1]，上下文预算受限 [cite:p2]",
    }
    base.update(overrides)
    return RQBrief(**base)


def _prediction(**overrides) -> FalsificationPrediction:
    base = {
        "minimal_experiment": "在 200 条标注样本上对比有无检索增强",
        "metric": "幻觉率",
        "expected_direction": "decrease",
        "load_bearing_variable": "检索增强上下文",
        "negative_control": "改用 BM25 召回替代",
    }
    base.update(overrides)
    return FalsificationPrediction(**base)


def _codes(issues) -> list:
    return [issue.code for issue in issues]


# ── 结构检查 ────────────────────────────────────────────────────────────────


def test_complete_prediction_has_no_structure_issue():
    assert falsification_structure_check(_prediction()) == ()


def test_missing_experiment_is_advisory():
    issues = falsification_structure_check(_prediction(minimal_experiment="  "))
    assert _codes(issues) == ["missing_experiment"]
    assert not any(issue.blocking for issue in issues)


def test_missing_metric_is_advisory():
    issues = falsification_structure_check(_prediction(metric=""))
    assert "missing_metric" in _codes(issues)


def test_invalid_direction_is_advisory():
    issues = falsification_structure_check(_prediction(expected_direction="也许会变好"))
    assert "invalid_direction" in _codes(issues)


def test_generic_load_bearing_variable_is_rejected():
    issues = falsification_structure_check(_prediction(load_bearing_variable="模型"))
    assert "unnamed_load_bearing" in _codes(issues)


def test_empty_load_bearing_variable_is_rejected():
    issues = falsification_structure_check(_prediction(load_bearing_variable=""))
    assert "unnamed_load_bearing" in _codes(issues)


def test_missing_control_is_advisory():
    issues = falsification_structure_check(_prediction(negative_control=""))
    assert "missing_control" in _codes(issues)


def test_tautological_control_is_detected():
    issues = falsification_structure_check(
        _prediction(negative_control="去掉检索增强上下文")
    )
    assert "tautological_control" in _codes(issues)


def test_tautological_control_in_english_is_detected():
    issues = falsification_structure_check(
        _prediction(
            load_bearing_variable="retrieval augmentation",
            negative_control="remove retrieval augmentation entirely",
        )
    )
    assert "tautological_control" in _codes(issues)


def test_alternative_control_is_not_tautological():
    issues = falsification_structure_check(
        _prediction(negative_control="改用 BM25 召回替代检索增强上下文")
    )
    assert "tautological_control" not in _codes(issues)


def test_control_unrelated_to_variable_is_not_tautological():
    issues = falsification_structure_check(_prediction(negative_control="关闭缓存层"))
    assert "tautological_control" not in _codes(issues)


# ── 证伪判定 ────────────────────────────────────────────────────────────────


def test_unexecuted_prediction_never_blocks():
    result = check_falsification(_brief(falsification_predictions=(_prediction(),)))
    assert not result.blocking
    assert result.prediction_count == 1


def test_executed_prediction_without_observation_blocks():
    result = check_falsification(
        _brief(falsification_predictions=(_prediction(executed=True),))
    )
    assert result.blocking
    assert "missing_observation" in _codes(result.issues)


def test_falsified_prediction_blocks():
    result = check_falsification(
        _brief(
            falsification_predictions=(
                _prediction(executed=True, observed_direction="increase"),
            )
        )
    )
    assert result.blocking
    assert "falsified" in _codes(result.issues)


def test_confirmed_prediction_does_not_block():
    result = check_falsification(
        _brief(
            falsification_predictions=(
                _prediction(executed=True, observed_direction="decrease"),
            )
        )
    )
    assert not result.blocking
    assert not _codes(result.issues)


def test_chinese_direction_is_normalized_when_comparing():
    result = check_falsification(
        _brief(
            falsification_predictions=(
                _prediction(
                    expected_direction="下降",
                    executed=True,
                    observed_direction="下降",
                ),
            )
        )
    )
    assert not result.blocking
    assert "falsified" not in _codes(result.issues)


def test_chinese_observed_direction_detects_falsification():
    result = check_falsification(
        _brief(
            falsification_predictions=(
                _prediction(
                    expected_direction="下降",
                    executed=True,
                    observed_direction="上升",
                ),
            )
        )
    )
    assert result.blocking
    assert "falsified" in _codes(result.issues)


def test_no_prediction_is_advisory_only():
    result = check_falsification(_brief())
    assert not result.blocking
    assert _codes(result.issues) == ["no_falsification_prediction"]


def test_issue_subject_identifies_prediction_index():
    result = check_falsification(
        _brief(
            falsification_predictions=(
                _prediction(),
                _prediction(minimal_experiment=""),
            )
        )
    )
    subjects = {issue.subject for issue in result.issues}
    assert "prediction[1]" in subjects


# ── naive baseline ──────────────────────────────────────────────────────────


def test_missing_naive_baseline_is_flagged():
    issues = check_naive_baseline(_brief())
    assert _codes(issues) == ["missing_naive_baseline"]


def test_incomplete_naive_baseline_is_flagged():
    issues = check_naive_baseline(
        _brief(naive_baseline=NaiveBaseline(naive_approach="直接用 FAQ 检索", why_insufficient=""))
    )
    assert _codes(issues) == ["missing_naive_rationale"]


def test_complete_naive_baseline_passes():
    issues = check_naive_baseline(
        _brief(
            naive_baseline=NaiveBaseline(
                naive_approach="直接用 FAQ 检索",
                why_insufficient="覆盖率不足 30%，无法覆盖长尾问题",
            )
        )
    )
    assert issues == ()


# ── 三轴评分 ────────────────────────────────────────────────────────────────


def _axes(**overrides) -> IdeaQuality:
    base = {
        "axes": (
            IdeaQualityAxis(axis="A", score=4, evidence=("检索增强能否降低长文本问答的幻觉率？",)),
            IdeaQualityAxis(axis="B", score=4, evidence=("对照实验",)),
            IdeaQualityAxis(axis="C", score=4, evidence=("接入检索增强后幻觉率下降",)),
        ),
        "pairwise_wins": 3,
        "pairwise_losses": 1,
    }
    base.update(overrides)
    return IdeaQuality(**base)


def test_missing_idea_quality_is_unrated():
    result = check_idea_quality(_brief(), "任意原文")
    assert result.verdict == "unrated"
    assert "missing_idea_quality" in _codes(result.issues)


def test_missing_axis_is_unrated():
    result = check_idea_quality(
        _brief(idea_quality=IdeaQuality(axes=(IdeaQualityAxis(axis="A", score=4),))),
        "原文",
    )
    assert result.verdict == "unrated"
    assert "missing_axis" in _codes(result.issues)


def test_axis_without_evidence_is_flagged():
    result = check_idea_quality(
        _brief(
            idea_quality=IdeaQuality(
                axes=(
                    IdeaQualityAxis(axis="A", score=4),
                    IdeaQualityAxis(axis="B", score=4),
                    IdeaQualityAxis(axis="C", score=4),
                )
            )
        ),
        "原文",
    )
    assert "axis_without_evidence" in _codes(result.issues)


def test_ungrounded_evidence_is_flagged():
    result = check_idea_quality(
        _brief(
            idea_quality=IdeaQuality(
                axes=(
                    IdeaQualityAxis(axis="A", score=4, evidence=("原文里根本没有的句子",)),
                    IdeaQualityAxis(axis="B", score=4, evidence=("对照实验",)),
                    IdeaQualityAxis(axis="C", score=4, evidence=("接入检索增强后幻觉率下降",)),
                )
            )
        ),
        "检索增强能否降低长文本问答的幻觉率？\n对照实验\n接入检索增强后幻觉率下降",
    )
    assert "evidence_not_grounded" in _codes(result.issues)


def test_grounded_evidence_passes():
    source = "检索增强能否降低长文本问答的幻觉率？\n对照实验\n接入检索增强后幻觉率下降"
    result = check_idea_quality(_brief(idea_quality=_axes()), source)
    assert result.verdict == "strong"
    assert not _codes(result.issues)


def test_low_score_on_axis_a_is_borderline():
    source = "检索增强能否降低长文本问答的幻觉率？\n对照实验\n接入检索增强后幻觉率下降"
    result = check_idea_quality(
        _brief(
            idea_quality=IdeaQuality(
                axes=(
                    IdeaQualityAxis(axis="A", score=2, evidence=("检索增强能否降低长文本问答的幻觉率？",)),
                    IdeaQualityAxis(axis="B", score=4, evidence=("对照实验",)),
                    IdeaQualityAxis(axis="C", score=4, evidence=("接入检索增强后幻觉率下降",)),
                )
            )
        ),
        source,
    )
    assert result.verdict == "borderline"


def test_low_score_on_axis_c_is_borderline():
    source = "检索增强能否降低长文本问答的幻觉率？\n对照实验\n接入检索增强后幻觉率下降"
    result = check_idea_quality(
        _brief(
            idea_quality=IdeaQuality(
                axes=(
                    IdeaQualityAxis(axis="A", score=4, evidence=("检索增强能否降低长文本问答的幻觉率？",)),
                    IdeaQualityAxis(axis="B", score=4, evidence=("对照实验",)),
                    IdeaQualityAxis(axis="C", score=1, evidence=("接入检索增强后幻觉率下降",)),
                )
            )
        ),
        source,
    )
    assert result.verdict == "borderline"


def test_middle_scores_are_normal():
    source = "检索增强能否降低长文本问答的幻觉率？\n对照实验\n接入检索增强后幻觉率下降"
    result = check_idea_quality(
        _brief(
            idea_quality=IdeaQuality(
                axes=(
                    IdeaQualityAxis(axis="A", score=3, evidence=("检索增强能否降低长文本问答的幻觉率？",)),
                    IdeaQualityAxis(axis="B", score=3, evidence=("对照实验",)),
                    IdeaQualityAxis(axis="C", score=3, evidence=("接入检索增强后幻觉率下降",)),
                )
            )
        ),
        source,
    )
    assert result.verdict == "normal"


@pytest.mark.parametrize("score", [0, 6, -1])
def test_out_of_range_score_is_flagged(score):
    result = check_idea_quality(
        _brief(
            idea_quality=IdeaQuality(
                axes=(
                    IdeaQualityAxis(axis="A", score=score, evidence=("对照实验",)),
                    IdeaQualityAxis(axis="B", score=4, evidence=("对照实验",)),
                    IdeaQualityAxis(axis="C", score=4, evidence=("对照实验",)),
                )
            )
        ),
        "对照实验",
    )
    assert "invalid_score" in _codes(result.issues)


# ── 原文拼装与总报告 ────────────────────────────────────────────────────────


def test_build_source_text_includes_brief_and_turns():
    brief = _brief()
    turns = (IdeationTurn(role="user", content="我关注长文本问答", turn_number=1),)
    source = build_source_text(brief, turns)
    assert "检索增强能否降低长文本问答的幻觉率？" in source
    assert "接入检索增强后幻觉率下降" in source
    assert "对照实验" in source
    assert "我关注长文本问答" in source


def test_evaluate_brief_quality_collects_all_issues():
    report = evaluate_brief_quality(_brief(), "")
    codes = _codes(report.issues)
    assert "no_falsification_prediction" in codes
    assert "missing_naive_baseline" in codes
    assert "missing_idea_quality" in codes
    assert not report.blocking
    assert report.verdict == "unrated"


def test_evaluate_brief_quality_reports_blocking():
    report = evaluate_brief_quality(
        _brief(
            falsification_predictions=(
                _prediction(executed=True, observed_direction="increase"),
            )
        ),
        "",
    )
    assert report.blocking
    assert report.verdict == "blocked"


def test_evaluate_brief_quality_passes_complete_brief():
    source = "检索增强能否降低长文本问答的幻觉率？\n对照实验\n接入检索增强后幻觉率下降"
    report = evaluate_brief_quality(
        _brief(
            falsification_predictions=(
                _prediction(executed=True, observed_direction="decrease"),
            ),
            naive_baseline=NaiveBaseline(
                naive_approach="直接用 FAQ 检索",
                why_insufficient="覆盖率不足 30%",
            ),
            idea_quality=_axes(),
        ),
        source,
    )
    assert not report.blocking
    assert report.verdict == "pass"
    assert not report.issues


def test_check_bottleneck_contract_codes():
    assert _codes(check_bottleneck(_brief(bottleneck_statement=""))) == [
        "missing_bottleneck"
    ]
    assert _codes(check_bottleneck(_brief(bottleneck_statement="失效 [cite:p1]"))) == [
        "bottleneck_needs_citations"
    ]
    assert _codes(
        check_bottleneck(
            _brief(bottleneck_statement="失效 [cite:p1] [cite:p2]，我们提出新方法")
        )
    ) == ["bottleneck_mentions_solution"]
    assert check_bottleneck(_brief()) == ()


def test_check_user_direction_grounding_and_disposition():
    source = "我想做图记忆增强的检索"
    base = {"user_direction": "图记忆增强的检索"}
    assert _codes(check_user_direction(_brief(**base), source)) == [
        "missing_direction_disposition"
    ]
    ok = check_user_direction(
        _brief(
            **base,
            user_direction_disposition=UserDirectionDisposition(verdict="adopted"),
        ),
        source,
    )
    assert ok == ()
    departed = check_user_direction(
        _brief(
            **base,
            user_direction_disposition=UserDirectionDisposition(
                verdict="departed", reason=""
            ),
        ),
        source,
    )
    assert _codes(departed) == ["departed_without_reason"]
    not_grounded = check_user_direction(
        _brief(
            user_direction="完全不同的方向",
            user_direction_disposition=UserDirectionDisposition(verdict="n_a"),
        ),
        source,
    )
    assert _codes(not_grounded) == ["direction_not_grounded"]


def test_check_method_lineage_old_ancestor():
    old = check_method_lineage(
        _brief(method_lineage=(MethodLineageNode(name="早期的图检索", age_years=20),))
    )
    assert _codes(old) == ["old_method_lineage"]
    recent = check_method_lineage(
        _brief(method_lineage=(MethodLineageNode(name="近年的图检索", age_years=3),))
    )
    assert recent == ()


def test_bottleneck_duplicate_citation_counts_once():
    # 同一文献重复引用只算 1 篇
    issues = check_bottleneck(
        _brief(bottleneck_statement="现有方法失效 [cite:p1]，而且仍然失效 [cite:p1]")
    )
    assert _codes(issues) == ["bottleneck_needs_citations"]


def test_user_direction_grounded_against_initial_direction():
    brief = _brief(
        user_direction="联邦学习的隐私风险",
        user_direction_disposition=UserDirectionDisposition(verdict="adopted"),
    )
    source = build_source_text(
        brief, (), initial_direction="我想研究联邦学习的隐私风险"
    )
    assert "联邦学习的隐私风险" in source
    assert check_user_direction(brief, source) == ()


def test_method_lineage_age_type_coercion():
    # 非整型年龄容错（不抛 TypeError）
    weird = MethodLineageNode(name="x", age_years="20")  # type: ignore[arg-type]
    assert _codes(check_method_lineage(_brief(method_lineage=(weird,)))) == [
        "old_method_lineage"
    ]
    bad = MethodLineageNode(name="y", age_years="old")  # type: ignore[arg-type]
    assert check_method_lineage(_brief(method_lineage=(bad,))) == ()
