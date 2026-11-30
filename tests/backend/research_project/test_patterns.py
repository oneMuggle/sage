from dataclasses import fields

from backend.research_project.patterns import ResearchPattern, load_patterns


def test_load_patterns_returns_list():
    patterns = load_patterns()
    assert isinstance(patterns, tuple)
    assert len(patterns) == 6


def test_pattern_fields():
    patterns = load_patterns()
    pattern = patterns[0]
    assert isinstance(pattern.id, str)
    assert isinstance(pattern.name, str)
    assert isinstance(pattern.description, str)
    assert isinstance(pattern.trigger_signals, tuple)
    assert isinstance(pattern.examples, tuple)


def test_pattern_is_dataclass():
    field_names = [f.name for f in fields(ResearchPattern)]
    assert "id" in field_names
    assert "name" in field_names
    assert "trigger_signals" in field_names
