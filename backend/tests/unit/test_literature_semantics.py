"""claim 语义支撑确定性分级（Layer 3c）的单元测试。"""

from __future__ import annotations

from backend.literature.semantics import (
    SEMANTIC_CLASSES,
    SUPPORT_LEVELS,
    classify_semantic_class,
    content_tokens,
    has_content_overlap,
    level_for_verdict,
    semantic_class_for_verdict,
)


class TestSupportLevels:
    def test_supported_verdict_maps_to_supported_level(self) -> None:
        assert level_for_verdict("supported") == "supported"

    def test_flagged_verdict_maps_to_weak_level(self) -> None:
        assert level_for_verdict("flagged") == "weak"

    def test_unclear_verdict_maps_to_weak_level(self) -> None:
        assert level_for_verdict("unclear") == "weak"

    def test_unsupported_verdict_maps_to_contradicted_level(self) -> None:
        assert level_for_verdict("unsupported") == "contradicted"

    def test_unresolved_verdict_maps_to_weak_level(self) -> None:
        assert level_for_verdict("unresolved") == "weak"

    def test_unknown_verdict_falls_back_to_weak(self) -> None:
        assert level_for_verdict("totally-unknown") == "weak"

    def test_empty_verdict_falls_back_to_weak(self) -> None:
        assert level_for_verdict("") == "weak"

    def test_verdict_is_case_insensitive(self) -> None:
        assert level_for_verdict("SUPPORTED") == "supported"

    def test_support_level_ordering_is_strict(self) -> None:
        assert (
            SUPPORT_LEVELS["supported"]
            < SUPPORT_LEVELS["weak"]
            < SUPPORT_LEVELS["contradicted"]
        )


class TestSemanticClassForVerdict:
    def test_supported_maps_to_none(self) -> None:
        assert semantic_class_for_verdict("supported") == "none"

    def test_flagged_maps_to_partial_scope(self) -> None:
        assert semantic_class_for_verdict("flagged") == "partial_scope"

    def test_unclear_maps_to_partial_scope(self) -> None:
        assert semantic_class_for_verdict("unclear") == "partial_scope"

    def test_unsupported_maps_to_no_support(self) -> None:
        assert semantic_class_for_verdict("unsupported") == "no_support"

    def test_unresolved_maps_to_evidence_missing(self) -> None:
        assert semantic_class_for_verdict("unresolved") == "evidence_missing"

    def test_every_result_is_a_known_semantic_class(self) -> None:
        verdicts = (
            "supported",
            "flagged",
            "unclear",
            "unsupported",
            "unresolved",
            "unverified",
            "unknown",
        )
        for verdict in verdicts:
            assert semantic_class_for_verdict(verdict) in SEMANTIC_CLASSES


class TestContentTokens:
    def test_chinese_bigrams_are_extracted(self) -> None:
        tokens = content_tokens("显著提升")
        assert "显著" in tokens
        assert "著提" in tokens

    def test_latin_stopwords_are_dropped(self) -> None:
        tokens = content_tokens("the effect of intervention")
        assert "the" not in tokens
        assert "intervention" in tokens

    def test_empty_text_yields_no_tokens(self) -> None:
        assert content_tokens("") == set()


class TestContentOverlap:
    def test_overlapping_chinese_text_detected(self) -> None:
        assert has_content_overlap("干预显著提升了准确率", "准确率显著提升") is True

    def test_unrelated_text_has_no_overlap(self) -> None:
        assert has_content_overlap("干预提升了准确率", "本文综述了元分析方法") is False

    def test_empty_claim_has_no_overlap(self) -> None:
        assert has_content_overlap("", "任意引文") is False


class TestClassifySemanticClass:
    def test_matching_polarity_returns_none(self) -> None:
        result = classify_semantic_class(
            "干预显著提升了模型准确率", "实验结果显示干预显著提升了模型准确率"
        )
        assert result == "none"

    def test_contradicting_negation_returns_direction_mismatch(self) -> None:
        result = classify_semantic_class(
            "干预显著提升了模型准确率", "干预对模型准确率不显著"
        )
        assert result == "direction_mismatch"

    def test_overclaim_certainty_returns_partial_scope(self) -> None:
        result = classify_semantic_class(
            "所有方法都能提升准确率", "实验结果显示干预提升了准确率"
        )
        assert result == "partial_scope"

    def test_unrelated_quote_returns_partial_scope(self) -> None:
        result = classify_semantic_class(
            "干预显著提升了模型准确率", "本文提出了一种新的元分析方法"
        )
        assert result == "partial_scope"

    def test_empty_claim_returns_partial_scope(self) -> None:
        assert classify_semantic_class("", "任意引文") == "partial_scope"

    def test_empty_quote_returns_partial_scope(self) -> None:
        assert classify_semantic_class("任意主张", "") == "partial_scope"

    def test_result_is_always_a_known_class(self) -> None:
        samples = [
            ("干预提升准确率", "干预提升准确率"),
            ("干预提升准确率", "干预不显著"),
            ("", ""),
        ]
        for claim, quote in samples:
            assert classify_semantic_class(claim, quote) in SEMANTIC_CLASSES
