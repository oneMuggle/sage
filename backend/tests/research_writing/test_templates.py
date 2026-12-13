"""模板加载器测试。"""

from __future__ import annotations

import pytest

from backend.literature.pipeline_models import validate_section_id
from backend.research_writing.templates import (
    get_template,
    list_templates,
    load_templates,
    reset_template_cache,
)


@pytest.fixture(autouse=True)
def _clear_cache():
    reset_template_cache()
    yield
    reset_template_cache()


EXPECTED_IDS = {"case_study", "imrad", "literature_review", "theoretical"}


def test_load_all_templates():
    templates = load_templates()
    assert set(templates.keys()) == EXPECTED_IDS


def test_list_templates_sorted():
    result = list_templates()
    ids = [t.id for t in result]
    assert ids == sorted(ids)
    assert set(ids) == EXPECTED_IDS


def test_section_ids_unique_and_valid():
    for template in list_templates():
        seen = set()
        for section in template.sections:
            assert section.id not in seen
            seen.add(section.id)
            assert validate_section_id(section.id)


def test_orders_continuous():
    for template in list_templates():
        orders = sorted(s.order for s in template.sections)
        assert orders == list(range(len(template.sections)))


def test_target_words_valid():
    for template in list_templates():
        for section in template.sections:
            assert section.target_words_min >= 0
            assert section.target_words_max >= section.target_words_min
            assert section.min_sources >= 0


def test_get_template_known():
    template = get_template("imrad")
    assert template.id == "imrad"
    assert template.name


def test_get_template_unknown():
    with pytest.raises(ValueError, match="未知写作模板"):
        get_template("nonexistent_template")


def test_cache_returns_same_object():
    first = load_templates()
    second = load_templates()
    assert first is second
