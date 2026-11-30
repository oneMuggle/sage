"""Tests for research pattern loading from YAML configuration."""

from backend.research_project.patterns import ResearchPattern, load_patterns


def test_load_patterns_returns_tuple():
    patterns = load_patterns()
    assert isinstance(patterns, tuple)
    assert len(patterns) >= 6


def test_pattern_fields():
    patterns = load_patterns()
    method_transfer = next(p for p in patterns if p.id == "method_transfer")
    assert method_transfer.name == "方法迁移"
    assert len(method_transfer.trigger_signals) >= 1
    assert len(method_transfer.examples) >= 1


def test_pattern_is_frozen_dataclass():
    patterns = load_patterns()
    p = patterns[0]
    assert isinstance(p, ResearchPattern)
    assert hasattr(p, "id")
    assert hasattr(p, "name")
    assert hasattr(p, "description")
    assert hasattr(p, "trigger_signals")
    assert hasattr(p, "examples")


def test_pattern_immutable():
    patterns = load_patterns()
    p = patterns[0]
    try:
        p.id = "other"  # type: ignore[misc]
        raise AssertionError("frozen dataclass should reject mutation")
    except AttributeError:
        pass


def test_all_six_pattern_ids_present():
    patterns = load_patterns()
    ids = {p.id for p in patterns}
    expected = {
        "method_transfer",
        "problem_reframing",
        "comparative_evaluation",
        "deficiency_repair",
        "combination_innovation",
        "scalability_validation",
    }
    assert ids == expected


def test_load_patterns_cached():
    first = load_patterns()
    second = load_patterns()
    assert first is second
