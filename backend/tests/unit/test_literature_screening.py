"""PRISMA 系统综述筛选（screening.py）测试。"""

from __future__ import annotations

import json

import pytest

from backend.literature.models import PaperRecord
from backend.literature.screening import (
    PRISMA_FILE,
    OverrideDecision,
    ScreeningCriteria,
    load_report,
    persist_report,
    screen_papers,
)


def _paper(
    key="p1",
    title="Paper One",
    year="2024",
    abstract="",
    doi=None,
    authors=("Alice Zhang",),
):
    return PaperRecord(
        paper_key=key,
        title=title,
        authors=authors,
        year=year,
        abstract=abstract,
        doi=doi,
    )


def test_dedup_by_doi_and_normalized_title():
    papers = [
        _paper("p1", title="Learning X", doi="10.1/ABC"),
        _paper("p2", title="Other", doi="10.1/abc"),
        _paper("p3", title="Learning  X!"),
        _paper("p4", title="Unique Paper"),
    ]
    report = screen_papers(papers)
    decisions = {item["paper_key"]: item for item in report["items"]}
    assert decisions["p1"]["decision"] == "include"
    assert decisions["p2"]["decision"] == "duplicate"
    assert decisions["p2"]["duplicate_of"] == "p1"
    assert decisions["p3"]["decision"] == "duplicate"
    assert decisions["p3"]["duplicate_of"] == "p1"
    assert decisions["p4"]["decision"] == "include"
    flow = report["flow"]
    assert flow["records_identified"] == 4
    assert flow["duplicates_removed"] == 2
    assert flow["records_screened"] == 2
    assert flow["studies_included"] == 2
    assert flow["records_excluded"] == 0


def test_dedup_is_transitive_across_title_and_doi():
    papers = [
        _paper("p1", title="Deep Learning", doi=None),
        _paper("p2", title="Deep Learning", doi="10.1/x"),
        _paper("p3", title="Deep Learning for Vision", doi="10.1/x"),
    ]
    report = screen_papers(papers)
    decisions = {item["paper_key"]: item for item in report["items"]}
    assert decisions["p2"]["decision"] == "duplicate"
    assert decisions["p2"]["duplicate_of"] == "p1"
    assert decisions["p3"]["decision"] == "duplicate"
    assert decisions["p3"]["duplicate_of"] == "p1"
    assert report["flow"]["duplicates_removed"] == 2
    assert report["flow"]["records_screened"] == 1
    assert report["flow"]["studies_included"] == 1


def test_dedup_normalizes_doi_prefix_and_paper_key_fallback():
    papers = [
        _paper("p1", title="Alpha", doi="https://doi.org/10.1/ABC"),
        _paper("p2", title="Beta", doi="10.1/abc"),
        _paper("doi:10.1/abc", title="Gamma", doi=None),
    ]
    report = screen_papers(papers)
    decisions = {item["paper_key"]: item for item in report["items"]}
    assert decisions["p1"]["decision"] == "include"
    assert decisions["p2"]["decision"] == "duplicate"
    assert decisions["p2"]["duplicate_of"] == "p1"
    assert decisions["doi:10.1/abc"]["decision"] == "duplicate"
    assert decisions["doi:10.1/abc"]["duplicate_of"] == "p1"
    assert report["flow"]["records_screened"] == 1


def test_criteria_year_exclude_include_keywords():
    papers = [
        _paper("old", title="Old Study", year="2015"),
        _paper("ok", title="LLM Hallucination Detection", year="2024", abstract="A survey"),
        _paper("kw", title="Retracted: LLM Hallucination", year="2023"),
        _paper("off", title="Cooking Recipes", year="2024"),
        _paper("noyear", title="LLM Hallucination without year", year=None),
    ]
    criteria = ScreeningCriteria.from_dict(
        {
            "include_keywords": ["hallucination"],
            "exclude_keywords": ["retracted"],
            "min_year": 2020,
            "max_year": 2025,
        }
    )
    report = screen_papers(papers, criteria)
    decisions = {item["paper_key"]: item for item in report["items"]}
    assert decisions["ok"]["decision"] == "include"
    assert decisions["old"]["decision"] == "exclude"
    assert decisions["old"]["reason"] == "year_out_of_range"
    assert decisions["kw"]["reason"] == "excluded_keyword:retracted"
    assert decisions["off"]["reason"] == "no_include_keyword"
    assert decisions["noyear"]["reason"] == "year_out_of_range"
    flow = report["flow"]
    assert flow["records_screened"] == 5
    assert flow["records_excluded"] == 4
    assert flow["studies_included"] == 1
    assert flow["exclusion_reasons"] == {
        "year_out_of_range": 2,
        "excluded_keyword:retracted": 1,
        "no_include_keyword": 1,
    }
    assert report["criteria"]["min_year"] == 2020


def test_overrides_include_and_exclude():
    papers = [
        _paper("a", title="LLM Study", year="2024"),
        _paper("b", title="Other Study", year="2024"),
    ]
    criteria = ScreeningCriteria(include_keywords=("llm",))
    overrides = [
        OverrideDecision(paper_key="b", decision="include", reason="手动纳入"),
        OverrideDecision(paper_key="a", decision="exclude", reason="重复研究"),
    ]
    report = screen_papers(papers, criteria, overrides)
    decisions = {item["paper_key"]: item for item in report["items"]}
    assert decisions["b"]["decision"] == "include"
    assert decisions["b"]["reason"] == "手动纳入"
    assert decisions["a"]["decision"] == "exclude"
    assert decisions["a"]["reason"] == "重复研究"
    assert report["flow"]["studies_included"] == 1
    assert report["overrides"] == [
        {"paper_key": "b", "decision": "include", "reason": "手动纳入"},
        {"paper_key": "a", "decision": "exclude", "reason": "重复研究"},
    ]


def test_invalid_override_decision_raises():
    with pytest.raises(ValueError, match="非法人工覆盖决策"):
        screen_papers(
            [_paper()], overrides=[OverrideDecision(paper_key="p1", decision="maybe")]
        )


def test_criteria_from_dict_tolerates_strings():
    criteria = ScreeningCriteria.from_dict(
        {"include_keywords": ["a", " b "], "min_year": "2021", "max_year": None}
    )
    assert criteria.include_keywords == ("a", "b")
    assert criteria.min_year == 2021
    assert criteria.max_year is None


def test_persist_and_load_report_roundtrip(tmp_path):
    report = screen_papers([_paper()])
    path = persist_report(tmp_path, report)
    assert path == tmp_path / PRISMA_FILE
    loaded = load_report(tmp_path)
    assert loaded == report
    assert json.loads(path.read_text(encoding="utf-8"))["flow"]["records_identified"] == 1
    assert load_report(tmp_path / "missing") is None
