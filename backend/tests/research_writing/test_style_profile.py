"""风格校准画像（纯函数确定性统计）测试。"""

from __future__ import annotations

import pytest

from backend.research_writing.style_profile import (
    StyleProfile,
    build_style_profile,
    format_style_guidance,
)

pytestmark = pytest.mark.unit


def test_profile_english_stats_and_terms():
    sample = (
        "However, the model may fail. The study found a clear effect. "
        "Therefore, we suggest caution here.\n\n"
        "In contrast, the baseline showed stability. Nevertheless, therefore, "
        "the result may vary."
    )
    profile = build_style_profile([sample])
    assert profile.sample_count == 1
    assert profile.sentence_count == 5
    assert profile.paragraph_count == 2
    assert profile.avg_sentences_per_paragraph == 2.5
    assert profile.avg_sentence_words > 0
    assert profile.sentence_length_std >= 0
    transitions = [item.term for item in profile.transition_terms]
    assert "however" in transitions
    assert "therefore" in transitions
    hedging = [item.term for item in profile.hedging_terms]
    assert "may" in hedging
    reporting = [item.term for item in profile.reporting_verbs]
    assert "found" in reporting
    # top 词按次数降序
    counts = [item.count for item in profile.transition_terms]
    assert counts == sorted(counts, reverse=True)


def test_profile_chinese_terms():
    sample = "然而，现有方法可能失效。该研究发现显著差异。因此，我们提出新的框架。"
    profile = build_style_profile([sample])
    transitions = [item.term for item in profile.transition_terms]
    assert "然而" in transitions
    assert "因此" in transitions
    hedging = [item.term for item in profile.hedging_terms]
    assert "可能" in hedging
    reporting = [item.term for item in profile.reporting_verbs]
    assert "发现" in reporting
    assert "提出" in reporting


def test_empty_samples_raise():
    with pytest.raises(ValueError, match="至少需要一篇"):
        build_style_profile([])
    with pytest.raises(ValueError, match="至少需要一篇"):
        build_style_profile(["   ", ""])


def test_too_many_samples_raise():
    with pytest.raises(ValueError, match="样本数量过多"):
        build_style_profile(["样本。" for _ in range(6)])


def test_profile_dict_roundtrip():
    profile = build_style_profile(["The study found results. However, it may vary."])
    restored = StyleProfile.from_dict(profile.to_dict())
    assert restored == profile
    assert StyleProfile.from_dict(None) is None
    assert StyleProfile.from_dict({"sample_count": 1}) is None
    assert StyleProfile.from_dict({"hedging_terms": "bad"}) is None


def test_format_guidance_includes_priority_and_terms():
    profile = build_style_profile(["The study found results. However, it may vary."])
    text = format_style_guidance(profile)
    assert "学科规范" in text
    assert "个人风格" in text
    assert "样本数量：1 篇" in text
    assert "however" in text
    assert format_style_guidance(profile.to_dict()) == text
    assert format_style_guidance(None) == ""


def test_format_guidance_empty_terms_marker():
    profile = build_style_profile(["短句。"])
    text = format_style_guidance(profile)
    assert "（未检出显著偏好）" in text


def test_reporting_verbs_do_not_match_plain_not_or_show():
    profile = build_style_profile(
        ["This is not a finding. It is not shown. Do not fail; show me."]
    )
    terms = {item.term: item.count for item in profile.reporting_verbs}
    assert "noted" not in terms
    assert "showed" not in terms
