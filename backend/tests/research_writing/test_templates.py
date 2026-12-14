"""模板加载器测试。"""

from __future__ import annotations

import pytest
import yaml

from backend.literature.pipeline_models import validate_section_id
from backend.research_writing import templates as template_module
from backend.research_writing.templates import (
    _load_template_file,
    _parse_template,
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


def _valid_template() -> dict:
    return {
        "id": "mini",
        "name": "Mini",
        "description": "最小模板",
        "sections": [
            {
                "id": "intro",
                "title": "引言",
                "order": 0,
                "guidance": "写引言",
                "target_words": {"min": 100, "max": 200},
                "requires_citations": True,
                "min_sources": 1,
            }
        ],
    }


def _two_sections() -> dict:
    raw = _valid_template()
    raw["sections"].append(
        {
            "id": "method",
            "title": "方法",
            "order": 1,
            "guidance": "写方法",
            "target_words": {"min": 100, "max": 200},
            "requires_citations": False,
            "min_sources": 0,
        }
    )
    return raw


def test_parse_template_valid():
    template = _parse_template(_valid_template(), "模板 mini")
    assert template.id == "mini"
    assert template.name == "Mini"
    assert [section.id for section in template.sections] == ["intro"]
    section = template.sections[0]
    assert (section.target_words_min, section.target_words_max) == (100, 200)
    assert section.requires_citations is True
    assert section.min_sources == 1


def test_template_missing_field_rejected():
    raw = _valid_template()
    del raw["name"]
    with pytest.raises(ValueError, match="缺少字段"):
        _parse_template(raw, "T")


def test_template_unknown_field_rejected():
    raw = _valid_template()
    raw["extra"] = 1
    with pytest.raises(ValueError, match="未知字段"):
        _parse_template(raw, "T")


def test_template_must_be_object():
    with pytest.raises(ValueError, match="必须是对象"):
        _parse_template([], "T")


def test_template_id_must_match_pattern():
    raw = _valid_template()
    raw["id"] = "Bad Id"
    with pytest.raises(ValueError, match="id 非法"):
        _parse_template(raw, "T")


def test_sections_must_be_non_empty_list():
    for value in ([], "intro"):
        raw = _valid_template()
        raw["sections"] = value
        with pytest.raises(ValueError, match="非空数组"):
            _parse_template(raw, "T")


def test_section_must_be_object():
    raw = _valid_template()
    raw["sections"] = [1]
    with pytest.raises(ValueError, match="必须是对象"):
        _parse_template(raw, "T")


def test_section_id_invalid():
    raw = _valid_template()
    raw["sections"][0]["id"] = "bad id"
    with pytest.raises(ValueError, match="只能含"):
        _parse_template(raw, "T")


def test_section_order_must_be_int():
    raw = _valid_template()
    raw["sections"][0]["order"] = True
    with pytest.raises(ValueError, match="order 必须是整数"):
        _parse_template(raw, "T")


def test_requires_citations_must_be_bool():
    raw = _valid_template()
    raw["sections"][0]["requires_citations"] = "yes"
    with pytest.raises(ValueError, match="requires_citations 必须是布尔值"):
        _parse_template(raw, "T")


def test_min_sources_must_be_non_negative_int():
    raw = _valid_template()
    raw["sections"][0]["min_sources"] = "1"
    with pytest.raises(ValueError, match="min_sources 必须是整数"):
        _parse_template(raw, "T")

    raw = _valid_template()
    raw["sections"][0]["min_sources"] = -1
    with pytest.raises(ValueError, match="min_sources 不能为负"):
        _parse_template(raw, "T")


def test_guidance_must_be_str():
    raw = _valid_template()
    raw["sections"][0]["guidance"] = 123
    with pytest.raises(ValueError, match="guidance 必须是字符串"):
        _parse_template(raw, "T")


def test_title_name_description_must_be_non_empty():
    for field, where in (("title", "sections"), ("name", "template"), ("description", "template")):
        raw = _valid_template()
        if where == "sections":
            raw["sections"][0][field] = "   "
        else:
            raw[field] = ""
        with pytest.raises(ValueError, match="必须是非空字符串"):
            _parse_template(raw, "T")


def test_target_words_must_be_object():
    raw = _valid_template()
    raw["sections"][0]["target_words"] = "100-200"
    with pytest.raises(ValueError, match="target_words 必须是对象"):
        _parse_template(raw, "T")


def test_target_words_bounds_must_be_int():
    raw = _valid_template()
    raw["sections"][0]["target_words"] = {"min": True, "max": 200}
    with pytest.raises(ValueError, match="min 必须是整数"):
        _parse_template(raw, "T")

    raw = _valid_template()
    raw["sections"][0]["target_words"] = {"min": 100, "max": "200"}
    with pytest.raises(ValueError, match="max 必须是整数"):
        _parse_template(raw, "T")


def test_target_words_bounds_ordering():
    raw = _valid_template()
    raw["sections"][0]["target_words"] = {"min": -1, "max": 200}
    with pytest.raises(ValueError, match="min 不能为负"):
        _parse_template(raw, "T")

    raw = _valid_template()
    raw["sections"][0]["target_words"] = {"min": 200, "max": 100}
    with pytest.raises(ValueError, match="max 不能小于 min"):
        _parse_template(raw, "T")


def test_duplicate_section_ids_rejected():
    raw = _two_sections()
    raw["sections"][1]["id"] = "intro"
    with pytest.raises(ValueError, match="节 id 重复"):
        _parse_template(raw, "T")


def test_section_orders_must_be_continuous():
    raw = _two_sections()
    raw["sections"][1]["order"] = 2
    with pytest.raises(ValueError, match="order 必须从 0 起连续"):
        _parse_template(raw, "T")


def test_load_template_file_yaml_error(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("id: [unclosed", encoding="utf-8")
    with pytest.raises(ValueError, match="YAML 解析失败"):
        _load_template_file(path)


def test_load_templates_requires_at_least_one_file(tmp_path, monkeypatch):
    monkeypatch.setattr(template_module, "_TEMPLATES_DIR", tmp_path)
    with pytest.raises(ValueError, match="未找到任何写作模板"):
        load_templates()


def test_load_templates_rejects_duplicate_ids(tmp_path, monkeypatch):
    payload = yaml.safe_dump(_valid_template(), allow_unicode=True)
    (tmp_path / "a.yaml").write_text(payload, encoding="utf-8")
    (tmp_path / "b.yaml").write_text(payload, encoding="utf-8")
    monkeypatch.setattr(template_module, "_TEMPLATES_DIR", tmp_path)
    with pytest.raises(ValueError, match="模板 id 重复"):
        load_templates()
