"""种子文献真实池核验（P2-1）单元测试。"""

from __future__ import annotations

import json

from backend.research_ideation.literature_verify import (
    collect_workspace_papers,
    match_paper,
    verify_seeds,
)
from backend.research_ideation.models import SeedLiterature

PAPERS = [
    {
        "paper_key": "p1",
        "title": "Large Language Models for Hallucination Detection",
        "authors": ["Alice", "Bob"],
        "year": "2023",
        "url": "https://example.org/p1",
    },
    {
        "paper_key": "p2",
        "title": "检索增强生成综述",
        "authors": ["张三"],
        "year": "2024",
        "url": None,
    },
]


def _seed(title: str, relevance_note: str = "") -> SeedLiterature:
    return SeedLiterature(
        title=title,
        authors=(),
        year=None,
        url=None,
        relevance_note=relevance_note,
    )


def _write_papers(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


# ── collect ─────────────────────────────────────────────────────────────────


def test_collect_reads_runs_and_passport_and_dedupes(tmp_path):
    _write_papers(tmp_path / ".sage" / "literature_runs" / "run1" / "papers.jsonl", PAPERS)
    _write_papers(
        tmp_path / ".sage" / "literature_runs" / "run1" / "export" / "passport" / "papers.jsonl",
        [PAPERS[0], PAPERS[1]],
    )
    rows = collect_workspace_papers(str(tmp_path))
    assert [row["paper_key"] for row in rows] == ["p1", "p2"]


def test_collect_tolerates_bad_jsonl_file(tmp_path):
    bad = tmp_path / ".sage" / "literature_runs" / "run1" / "papers.jsonl"
    bad.parent.mkdir(parents=True)
    bad.write_text("not-json\n", encoding="utf-8")
    _write_papers(
        tmp_path / ".sage" / "literature_runs" / "run2" / "papers.jsonl",
        [PAPERS[0]],
    )
    rows = collect_workspace_papers(str(tmp_path))
    assert [row["paper_key"] for row in rows] == ["p1"]


def test_collect_missing_workspace_returns_empty(tmp_path):
    assert collect_workspace_papers(str(tmp_path / "nope")) == []


# ── match ───────────────────────────────────────────────────────────────────


def test_match_exact_title():
    matched = match_paper("Large Language Models for Hallucination Detection", PAPERS)
    assert matched is not None
    assert matched["paper_key"] == "p1"


def test_match_case_and_punctuation_insensitive():
    matched = match_paper("large language models for hallucination detection!", PAPERS)
    assert matched is not None
    assert matched["paper_key"] == "p1"


def test_match_containment():
    matched = match_paper("Hallucination Detection", PAPERS)
    assert matched is not None
    assert matched["paper_key"] == "p1"


def test_match_cjk_title():
    matched = match_paper("检索增强生成", PAPERS)
    assert matched is not None
    assert matched["paper_key"] == "p2"


def test_match_no_hit_returns_none():
    assert match_paper("Quantum Computing Survey", PAPERS) is None


# ── verify ──────────────────────────────────────────────────────────────────


def test_verify_marks_matched_seed_with_real_metadata():
    seeds = (_seed("检索增强生成综述", "相关"), _seed("Quantum Computing Survey"))
    verified = verify_seeds(seeds, PAPERS)

    assert verified[0].is_verified is True
    assert verified[0].verified_paper_key == "p2"
    assert verified[0].year == 2024
    assert verified[0].authors == ("张三",)
    assert verified[0].relevance_note == "相关"  # 保留原有说明

    assert verified[1].is_verified is False
    assert verified[1].title == "Quantum Computing Survey"


def test_verify_without_papers_marks_all_unverified():
    seeds = (_seed("检索增强生成综述"),)
    verified = verify_seeds(seeds, [])
    assert verified[0].is_verified is False


def test_verify_exposes_url_and_paper_key():
    seeds = (_seed("Large Language Models for Hallucination Detection"),)
    verified = verify_seeds(seeds, PAPERS)
    assert verified[0].verified_url == "https://example.org/p1"
    assert verified[0].url == "https://example.org/p1"
