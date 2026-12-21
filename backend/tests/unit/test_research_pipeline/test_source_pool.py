# backend/tests/unit/test_research_pipeline/test_source_pool.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""来源/事实池统一协议 + 阶段桥接 + 规划大纲 hint 测试。"""
from __future__ import annotations

from backend.research_pipeline.outline_hint import outline_hint_from_planning_items
from backend.research_pipeline.source_pool import (
    ORIGIN_LITERATURE,
    ORIGIN_ORCH_FACTS,
    ORIGIN_PASSPORT,
    PoolFact,
    PoolPaper,
    merge_pools,
    normalize_doi,
    normalize_title,
    pool_from_literature_papers,
    pool_from_orch_facts,
    pool_from_passport_papers,
    pool_stats,
)
from backend.research_pipeline.stage_bridge import (
    PHASE_TO_STAGES,
    bridge_report,
    pipeline_stage_to_phase,
    project_phase_for_completed,
)

# ── source_pool ──────────────────────────────────────────────


def test_normalize_doi_and_title() -> None:
    assert normalize_doi("https://doi.org/10.1000/ABC") == "10.1000/abc"
    assert normalize_doi("doi: 10.1000/xyz") == "10.1000/xyz"
    assert normalize_title("  Graph  Memory: A Survey! ") == "graph memory a survey"
    assert normalize_title("检索增强生成：综述") == "检索增强生成 综述"


def test_pool_from_literature_papers_adapts_rows() -> None:
    pool = pool_from_literature_papers(
        [
            {
                "paper_key": "p1",
                "title": "Graph Memory",
                "authors": ["Alice Zhang"],
                "year": 2024,
                "venue": "ACL",
                "doi": "10.1/x",
                "url": "https://example.com/p1",
            }
        ]
    )
    assert len(pool) == 1
    paper = pool[0]
    assert paper.key == "lit:p1"
    assert paper.origin == ORIGIN_LITERATURE
    assert paper.authors == ("Alice Zhang",)
    assert paper.year == "2024"
    assert paper.doi == "10.1/x"
    assert paper.aliases == ("p1",)


def test_pool_from_passport_papers_accepts_objects() -> None:
    class _P:
        paper_key = "p9"
        title = "Obj Paper"
        authors = ("Bob",)
        year = "2021"
        venue = "NeurIPS"
        doi = ""
        url = ""

    pool = pool_from_passport_papers([_P()])
    assert pool[0].key == "pp:p9"
    assert pool[0].origin == ORIGIN_PASSPORT
    assert pool[0].title == "Obj Paper"


def test_pool_from_orch_facts_and_dedupe() -> None:
    facts = pool_from_orch_facts(
        [
            {"text": "Fact one.", "source": "scout", "status": "active"},
            {"text": "fact  ONE!", "source": "tool", "status": "active"},
            {"text": "  "},
        ]
    )
    assert len(facts) == 2
    merged = merge_pools(facts)
    assert len(merged["facts"]) == 1
    assert merged["facts"][0].origin == ORIGIN_ORCH_FACTS
    assert merged["duplicates"][0]["reason"] == "fact_text"


def test_merge_pools_dedupes_by_doi_and_title_year() -> None:
    lit = pool_from_literature_papers(
        [
            {"paper_key": "p1", "title": "Graph Memory", "year": "2024", "doi": ""},
            {"paper_key": "p2", "title": "Other", "year": "2023", "doi": "10.1/a"},
        ]
    )
    pp = pool_from_passport_papers(
        [
            {"paper_key": "q1", "title": "Graph memory!", "year": "2024"},
            {
                "paper_key": "q2",
                "title": "Different title",
                "year": "2023",
                "doi": "https://doi.org/10.1/A",
            },
        ]
    )
    merged = merge_pools(lit, pp)
    keys = [p.key for p in merged["papers"]]
    assert keys == ["lit:p1", "lit:p2"]
    assert merged["papers"][0].aliases == ("p1", "q1")
    assert merged["papers"][1].aliases == ("p2", "q2")
    reasons = {d["reason"] for d in merged["duplicates"]}
    assert reasons == {"title_year", "doi"}


def test_merge_pools_keeps_same_title_different_year() -> None:
    a = pool_from_literature_papers(
        [{"paper_key": "p1", "title": "Survey", "year": "2020"}]
    )
    b = pool_from_literature_papers(
        [{"paper_key": "p2", "title": "Survey", "year": "2024"}]
    )
    merged = merge_pools(a, b)
    assert len(merged["papers"]) == 2


def test_pool_stats_counts_origins_and_doi() -> None:
    papers = pool_from_literature_papers(
        [
            {"paper_key": "p1", "title": "A", "doi": "10.1/1"},
            {"paper_key": "p2", "title": "B"},
        ]
    )
    facts = (PoolFact(text="f"),)
    stats = pool_stats(papers, facts)
    assert stats["paper_count"] == 2
    assert stats["fact_count"] == 1
    assert stats["paper_origins"] == {ORIGIN_LITERATURE: 2}
    assert stats["papers_with_doi"] == 1


def test_pool_paper_to_dict_round_shape() -> None:
    paper = PoolPaper(key="k", title="T", authors=("A",), year="2024")
    data = paper.to_dict()
    assert data["authors"] == ["A"]
    assert data["aliases"] == []


# ── stage_bridge ─────────────────────────────────────────────


def test_phase_to_stages_covers_all_pipeline_stages_except_none() -> None:
    covered = [s for stages in PHASE_TO_STAGES.values() for s in stages]
    assert len(covered) == 9
    assert PHASE_TO_STAGES["implementation"] == ()
    assert PHASE_TO_STAGES["writing"] == (
        "writing",
        "pre_integrity",
        "review",
        "revision",
        "post_integrity",
    )


def test_pipeline_stage_to_phase_maps_and_unknown() -> None:
    assert pipeline_stage_to_phase("POST_INTEGRITY") == "writing"
    assert pipeline_stage_to_phase("finalize") == "output"
    assert pipeline_stage_to_phase("nope") is None
    assert pipeline_stage_to_phase(None) is None


def test_project_phase_for_completed_takes_furthest() -> None:
    assert project_phase_for_completed([]) == "topic_selection"
    assert (
        project_phase_for_completed(["ideation", "literature"])
        == "literature_review"
    )
    assert (
        project_phase_for_completed(["ideation", "literature", "writing", "review"])
        == "writing"
    )
    assert project_phase_for_completed(["ideation", "finalize"]) == "output"


def test_bridge_report_alignment() -> None:
    report = bridge_report("writing", "review")
    assert report["mapped_phase"] == "writing"
    assert report["aligned"] is True
    assert report["known"] is True
    assert report["covered_stages"] == list(PHASE_TO_STAGES["writing"])

    mismatch = bridge_report("planning", "review")
    assert mismatch["aligned"] is False

    unknown = bridge_report("bogus", "review")
    assert unknown["known"] is False
    assert unknown["aligned"] is False


# ── outline_hint ─────────────────────────────────────────────


def test_outline_hint_takes_level_1_and_2_only() -> None:
    hint = outline_hint_from_planning_items(
        [
            {"id": "a", "title": "引言", "level": 1},
            {"id": "b", "title": "背景", "level": 2},
            {"id": "c", "title": "要点一", "level": 3},
            {"id": "d", "title": "方法", "level": 1},
        ]
    )
    assert hint is not None
    assert [s["title"] for s in hint["sections"]] == ["引言", "背景", "方法"]
    assert [s["id"] for s in hint["sections"]] == ["s01", "s02", "s03"]
    assert hint["sections"][0]["source_keys"] == []


def test_outline_hint_returns_none_for_empty_or_invalid() -> None:
    assert outline_hint_from_planning_items([]) is None
    assert outline_hint_from_planning_items(None) is None
    assert (
        outline_hint_from_planning_items([{"title": "x", "level": 3}]) is None
    )
    assert (
        outline_hint_from_planning_items([{"title": " ", "level": 1}]) is None
    )
    assert (
        outline_hint_from_planning_items([{"title": "x", "level": True}]) is None
    )
