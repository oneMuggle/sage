"""参考文献与引文格式（references.py）纯函数测试。"""

from __future__ import annotations

from typing import Optional

import pytest

from backend.literature.models import PaperRecord
from backend.research_writing.references import (
    REFERENCES_HEADING,
    check_draft_citations,
    format_draft_with_references,
    normalize_citation_style,
)


def _paper(
    key: str = "p1",
    title: str = "A Study",
    authors=("Alice Zhang",),
    year: str = "2020",
    venue: str = "Journal of Tests",
    doi: Optional[str] = "10.1000/x1",
    url: Optional[str] = None,
) -> PaperRecord:
    return PaperRecord(
        paper_key=key,
        title=title,
        authors=tuple(authors),
        year=year,
        venue=venue,
        doi=doi,
        url=url,
    )


def test_normalize_citation_style():
    assert normalize_citation_style(None) == "apa"
    assert normalize_citation_style("") == "apa"
    assert normalize_citation_style(" APA ") == "apa"
    assert normalize_citation_style("IEEE") == "ieee"
    with pytest.raises(ValueError, match="不支持的引文格式"):
        normalize_citation_style("mla")


def test_apa_single_citation_and_reference():
    result = format_draft_with_references("正文 [cite:p1]。", [_paper()], "apa")
    assert result.text.startswith("正文 (Zhang, 2020)。")
    assert REFERENCES_HEADING in result.text
    assert result.references == (
        "Alice Zhang (2020). A Study. *Journal of Tests*. https://doi.org/10.1000/x1",
    )
    assert result.cited_keys == ("p1",)
    assert result.unknown_keys == ()
    assert result.style == "apa"


def test_apa_author_variants():
    papers = [
        _paper(
            "a",
            authors=("Alice Zhang", "Bo Li"),
            year="2021",
            doi=None,
            url="https://e.org/x",
        ),
        _paper("b", authors=("Alice Zhang", "Bo Li", "Chen Wu"), year="2022"),
        _paper(
            "c",
            authors=(),
            year=None,
            title="Anonymous Work",
            venue=None,
            doi=None,
        ),
        _paper("d", authors=("Zhang, Alice",), year="2019"),
    ]
    result = format_draft_with_references(
        "[cite:a] [cite:b] [cite:c] [cite:d]", papers, "apa"
    )
    assert (
        "(Zhang & Li, 2021; Zhang et al., 2022; Anonymous, n.d.; Zhang, 2019)"
        in result.text
    )
    assert (
        "Alice Zhang, & Bo Li (2021). A Study. *Journal of Tests*. https://e.org/x"
        in result.references
    )
    assert (
        "Alice Zhang, Bo Li, & Chen Wu (2022). A Study. *Journal of Tests*. "
        "https://doi.org/10.1000/x1" in result.references
    )
    anonymous = [ref for ref in result.references if ref.startswith("Anonymous")]
    assert anonymous == ["Anonymous (n.d.). Anonymous Work."]


def test_apa_consecutive_run_merged():
    papers = [
        _paper("p1", authors=("Alice Zhang",), year="2020"),
        _paper("p2", authors=("Bo Li",), year="2021"),
    ]
    result = format_draft_with_references("正文 [cite:p1][cite:p2] 尾。", papers, "apa")
    assert "正文 (Zhang, 2020; Li, 2021) 尾。" in result.text


def test_apa_references_sorted_alphabetically():
    papers = [
        _paper("p1", title="Zeta", authors=("Alice Zhang",), year="2020"),
        _paper("p2", title="Alpha", authors=("Zoe Adams",), year="2019"),
    ]
    result = format_draft_with_references("[cite:p1] [cite:p2]", papers, "apa")
    assert result.references[0].startswith("Zoe Adams")
    assert result.references[1].startswith("Alice Zhang")


def test_ieee_numbering_and_references():
    papers = [
        _paper("p1", title="First Paper", authors=("Alice Zhang",), year="2020"),
        _paper(
            "p2",
            title="Second Paper",
            authors=("Bo Li", "Chen Wu"),
            year="2021",
            doi=None,
            url="https://e.org/p2",
        ),
    ]
    result = format_draft_with_references(
        "[cite:p2] 中间 [cite:p1] 再引 [cite:p2]。", papers, "ieee"
    )
    assert result.text.startswith("[1] 中间 [2] 再引 [1]。")
    assert result.references == (
        '[1] Bo Li, Chen Wu, "Second Paper," Journal of Tests, 2021. https://e.org/p2.',
        '[2] Alice Zhang, "First Paper," Journal of Tests, 2020. doi: 10.1000/x1.',
    )
    assert result.style == "ieee"


def test_unknown_keys_kept_verbatim():
    papers = [_paper("p1")]
    result = format_draft_with_references(
        "正文 [cite:ghost] 与 [cite:p1] 与 [cite:ghost]。", papers, "apa"
    )
    assert result.unknown_keys == ("ghost",)
    assert result.cited_keys == ("p1",)
    assert result.text.count("[cite:ghost]") == 2
    assert "(Zhang, 2020)" in result.text
    assert len(result.references) == 1


def test_mixed_run_known_and_unknown():
    papers = [_paper("p1")]
    result = format_draft_with_references("[cite:p1][cite:ghost]", papers, "apa")
    assert result.text.startswith("(Zhang, 2020) [cite:ghost]")
    assert result.unknown_keys == ("ghost",)


def test_no_citations_leaves_text_unchanged():
    result = format_draft_with_references("纯文本，无引用。", [_paper()], "apa")
    assert result.text == "纯文本，无引用。"
    assert REFERENCES_HEADING not in result.text
    assert result.references == ()
    assert result.cited_keys == ()


def test_unknown_style_rejected():
    with pytest.raises(ValueError, match="不支持的引文格式"):
        format_draft_with_references("正文", [], "mla")


def test_deterministic_output():
    papers = [_paper("p1"), _paper("p2", authors=("Bo Li",), year="2021")]
    draft = "正文 [cite:p1] 和 [cite:p2]。"
    first = format_draft_with_references(draft, papers, "ieee")
    second = format_draft_with_references(draft, papers, "ieee")
    assert first == second


# ── 单环节引用检查（check_draft_citations）─────────────────────────────────


def test_check_without_pool_reports_cited_keys_only():
    result = check_draft_citations(
        "正文 [cite:p1] 与 [cite:ghost] 和 [cite:p1]。", (), "apa"
    )
    assert result.checked is False
    assert result.style == "apa"
    assert result.paper_count == 0
    assert result.citation_count == 3
    assert result.cited_keys == ("p1", "ghost")
    assert result.unknown_keys == ()
    assert result.uncited_keys == ()
    assert result.references == ()


def test_check_with_pool_reports_cited_unknown_uncited_and_references():
    papers = [
        _paper("p1", title="First Study"),
        _paper("p2", title="Second Study", authors=("Bob Li",), year="2021"),
    ]
    result = check_draft_citations("正文 [cite:p1] [cite:ghost] [cite:p1]。", papers, "apa")
    assert result.checked is True
    assert result.paper_count == 2
    assert result.citation_count == 3
    assert result.cited_keys == ("p1",)
    assert result.unknown_keys == ("ghost",)
    assert result.uncited_keys == ("p2",)
    assert len(result.references) == 1
    assert "First Study" in result.references[0]


def test_check_ieee_style_numbering():
    papers = [_paper("p1"), _paper("p2", authors=("Bob Li",), year="2021")]
    result = check_draft_citations("[cite:p2] 与 [cite:p1]", papers, "ieee")
    assert result.style == "ieee"
    assert result.cited_keys == ("p2", "p1")
    assert result.references[0].startswith("[1]")
    assert result.uncited_keys == ()


def test_check_no_citations_but_pool_lists_uncited():
    result = check_draft_citations("纯文本，无引用。", [_paper("p1")], "apa")
    assert result.checked is True
    assert result.citation_count == 0
    assert result.cited_keys == ()
    assert result.uncited_keys == ("p1",)
    assert result.references == ()


def test_check_empty_draft_without_pool():
    result = check_draft_citations("", [], "apa")
    assert result.checked is False
    assert result.citation_count == 0
    assert result.cited_keys == ()


def test_check_unknown_style_rejected():
    with pytest.raises(ValueError, match="不支持的引文格式"):
        check_draft_citations("正文", [], "mla")
