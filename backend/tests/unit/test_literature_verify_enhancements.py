"""引用存在性门补强（verify.py）：arXiv / 标题相似度 / DOI 门 / 三值 / TTL 缓存。"""

from __future__ import annotations

from backend.literature import verify as verify_mod
from backend.literature.models import PaperRecord
from backend.literature.verify import (
    DOI_TITLE_SIMILARITY_THRESHOLD,
    ArxivLookup,
    CachedLookup,
    TTLMetadataCache,
    compare_metadata,
    lookup_with_cache,
    title_similarity,
    verify_paper_metadata,
)


class _StaticLookup:
    def __init__(self, name: str, candidate):
        self.name = name
        self._candidate = candidate

    def lookup(self, paper):
        return self._candidate


def _paper(**overrides) -> PaperRecord:
    base = {
        "paper_key": "p1",
        "title": "Graph Memory for Agents",
        "authors": ("Alice Zhang",),
        "year": "2026",
        "doi": "10.1/ok",
    }
    base.update(overrides)
    return PaperRecord(**base)


def test_arxiv_lookup_parses_atom_feed(monkeypatch):
    feed = (
        "<feed><entry>"
        "<title>Graph  Memory for Agents</title>"
        "<author><name>Alice Zhang</name></author>"
        "<published>2026-01-02T00:00:00Z</published>"
        "</entry></feed>"
    )
    captured = {}

    def fake_get_text(url, accept="application/atom+xml"):
        captured["url"] = url
        return feed

    monkeypatch.setattr(verify_mod, "_get_text", fake_get_text)
    paper = PaperRecord(paper_key="arxiv:2601.00001v2", title="Graph Memory for Agents")
    candidate = ArxivLookup().lookup(paper)
    assert candidate["title"] == "Graph Memory for Agents"
    assert candidate["authors"] == ["Alice Zhang"]
    assert candidate["year"] == "2026"
    assert candidate["source"] == "arxiv"
    # 版本号被剥离
    assert "2601.00001" in captured["url"]
    assert "v2" not in captured["url"]


def test_arxiv_lookup_returns_none_without_arxiv_id():
    assert ArxivLookup().lookup(_paper()) is None


def test_arxiv_lookup_fail_soft_on_network_error(monkeypatch):
    monkeypatch.setattr(verify_mod, "_get_text", lambda url, accept="": None)
    paper = PaperRecord(paper_key="arxiv:2601.00002", title="T")
    assert ArxivLookup().lookup(paper) is None


def test_title_similarity_bounds():
    assert title_similarity("Graph Memory", "graph memory") == 1.0
    assert title_similarity("", "x") == 0.0
    assert title_similarity("Graph Memory", "Graph Memory Survey") > 0.7
    assert title_similarity("Graph Memory", "Quantum Review") < DOI_TITLE_SIMILARITY_THRESHOLD


def test_verdict_doi_mismatch_is_lookup_false():
    paper = _paper(doi="10.9999/wrong")
    mismatched = {
        "title": "Quantum Chromodynamics Review",
        "authors": ["Bob Li"],
        "year": "2020",
    }
    verdict = verify_paper_metadata(
        paper,
        [_StaticLookup("crossref", mismatched), _StaticLookup("openalex", mismatched)],
    )
    assert verdict.status == "unverified"
    assert verdict.lookup_verified == "false"
    assert [c.get("reason") for c in verdict.checks] == [
        "doi_mismatch",
        "doi_mismatch",
    ]


def test_verdict_verified_true_and_no_data_unresolvable():
    paper = _paper()
    good = {"title": "Graph Memory for Agents", "authors": ["Zhang, Alice"], "year": "2026"}
    verified = verify_paper_metadata(
        paper, [_StaticLookup("crossref", good), _StaticLookup("openalex", good)]
    )
    assert verified.status == "verified"
    assert verified.lookup_verified == "true"

    no_data = verify_paper_metadata(paper, [_StaticLookup("crossref", None)])
    assert no_data.status == "unverified"
    assert no_data.lookup_verified == "unresolvable"

    skipped = verify_paper_metadata(
        PaperRecord(paper_key="p2", title="No identifiers"), [_StaticLookup("x", None)]
    )
    assert skipped.status == "skipped"
    assert skipped.lookup_verified == "skipped"


def test_compare_metadata_still_field_level():
    paper = _paper()
    match = compare_metadata(
        paper,
        {"title": "graph memory for agents", "authors": ["Zhang, Alice"], "year": "2026"},
    )
    assert match.matched is True


def test_ttl_cache_hit_expiry_and_stale(tmp_path):
    now = [1000.0]
    cache = TTLMetadataCache(
        tmp_path / "cache.json",
        ttl_days=90,
        stale_days=30,
        now=lambda: now[0],
    )
    cache.set("k", {"title": "T"})
    hit, value, age_days = cache.get("k")
    assert hit is True
    assert value["title"] == "T"
    assert age_days == 0

    now[0] += 31 * 86400
    hit, value, age_days = cache.get("k")
    assert hit is True
    assert age_days == 31
    assert cache.is_stale(age_days) is True

    now[0] += 60 * 86400  # 累计 91 天 > 90 天 TTL
    hit, value, age_days = cache.get("k")
    assert hit is False
    assert value is None


def test_cached_lookup_avoids_second_call(tmp_path):
    class CountingLookup:
        name = "fake"

        def __init__(self) -> None:
            self.calls = 0

        def lookup(self, paper):
            self.calls += 1
            return {"title": "T", "source": "fake"}

    inner = CountingLookup()
    wrapper = CachedLookup(inner, TTLMetadataCache(tmp_path / "cache.json"))
    paper = _paper()
    assert wrapper.lookup(paper) == wrapper.lookup(paper)
    assert inner.calls == 1


def test_lookup_with_cache_does_not_cache_negative(tmp_path):
    class NoneLookup:
        name = "none"

        def __init__(self) -> None:
            self.calls = 0

        def lookup(self, paper):
            self.calls += 1

    inner = NoneLookup()
    cache = TTLMetadataCache(tmp_path / "cache.json")
    paper = _paper()
    assert lookup_with_cache(inner, paper, cache)[0] is None
    assert lookup_with_cache(inner, paper, cache)[0] is None
    assert inner.calls == 2


def test_arxiv_id_extraction_handles_pdf_suffix_and_old_style_ids():
    pdf_paper = PaperRecord(
        paper_key="x1",
        title="T",
        url="https://arxiv.org/pdf/2401.00001v2.pdf",
    )
    assert verify_mod._arxiv_of(pdf_paper) == "2401.00001v2"
    old_paper = PaperRecord(
        paper_key="x2",
        title="T",
        url="https://arxiv.org/abs/cs/0601001",
    )
    assert verify_mod._arxiv_of(old_paper) == "cs/0601001"
