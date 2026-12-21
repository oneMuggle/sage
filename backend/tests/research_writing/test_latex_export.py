"""LaTeX 导出与 GB/T 7714 引文格式测试。"""

from __future__ import annotations

import pytest

from backend.research_writing.latex_export import (
    render_latex_bundle,
    sanitize_bib_key,
)
from backend.research_writing.references import (
    check_draft_citations,
    format_draft_with_references,
)

PAPERS = [
    {
        "paper_key": "p1",
        "title": "Graph Memory",
        "authors": ["Alice Zhang", "Bob Li"],
        "venue": "Journal of AI",
        "year": "2026",
        "doi": "10.1/x",
    },
    {
        "paper_key": "p2",
        "title": "Web Survey",
        "authors": ["Carol Wu", "Dan Li", "Eve Ma", "Frank Xu"],
        "year": "2025",
        "url": "https://example.com/p2",
    },
]


def test_gbt7714_inline_and_references():
    formatted = format_draft_with_references(
        "见 [cite:p1] 与 [cite:p2]。", PAPERS, "gbt7714"
    )
    assert formatted.style == "gbt7714"
    assert "见 [1] 与 [2]。" in formatted.text
    # 相邻引用 run（无间隔词）渲染为 [1], [2]
    joined = format_draft_with_references("[cite:p1][cite:p2]", PAPERS, "gbt7714")
    assert "[1], [2]" in joined.text
    assert formatted.references == (
        "[1] Alice Zhang, Bob Li. Graph Memory[J]. Journal of AI, 2026. https://doi.org/10.1/x.",
        "[2] Carol Wu, Dan Li, Eve Ma, et al. Web Survey[EB/OL]. 2025. https://example.com/p2.",
    )
    check = check_draft_citations("见 [cite:p1]。[cite:ghost]", PAPERS, "gbt7714")
    assert check.unknown_keys == ("ghost",)
    assert check.uncited_keys == ("p2",)


def test_sanitize_bib_key():
    used = set()
    assert sanitize_bib_key("doi:10.1/x", used) == "doi_10_1_x"
    assert sanitize_bib_key("123abc", used) == "ref_123abc"
    assert sanitize_bib_key("p1", used) == "p1"
    assert sanitize_bib_key("p1", used) == "p1_2"


def test_render_latex_bundle_converts_structure_and_citations():
    draft = (
        "# Intro\n\n"
        "我们提出 **bold** 与 *italic* 方法 [cite:p1] 与 [cite:ghost]。\n\n"
        "## Method\n\n段落二。\n\n"
        "## References\n\n[1] old entry"
    )
    bundle = render_latex_bundle(draft, PAPERS, style="apa")
    tex = bundle["tex"]
    assert "\\section*{Intro}" in tex
    assert "\\subsection*{Method}" in tex
    assert "\\textbf{bold}" in tex
    assert "\\emph{italic}" in tex
    assert "\\cite{p1}" in tex
    assert bundle["unknown_keys"] == ["ghost"]
    assert "[cite:ghost]" in tex
    assert "filecontents*" in tex
    assert "@article{p1," in tex
    assert "\\bibliography{references}" in tex
    assert "old entry" not in tex
    assert "\\documentclass{article}" in tex
    assert bundle["bib_keys"] == {"p1": "p1"}


def test_render_latex_bundle_escapes_latex_specials():
    draft = "50% 的 $x_1$ 与 a&b # 标记。"
    bundle = render_latex_bundle(draft, [], style="apa")
    body = bundle["tex"]
    assert "50\\%" in body
    assert "\\$x\\_1\\$" in body
    assert "a\\&b" in body
    assert "\\#" in body
    assert "\\bibliography" not in body


def test_render_latex_bundle_rejects_unknown_style():
    with pytest.raises(ValueError, match="bogus"):
        render_latex_bundle("x", [], style="bogus")


def test_bibtex_escaping_and_year_sanitized():
    papers = [
        {
            "paper_key": "p1",
            "title": "R&amp;D 50% accuracy_a #1",
            "authors": ["A_B"],
            "year": "2020},\n@article{evil,",
            "venue": "J",
        }
    ]
    bundle = render_latex_bundle("x [cite:p1]", papers)
    bib = bundle["bib"]
    assert "R\\&D 50\\% accuracy\\_a \\#1" in bib
    assert "year = {2020}" in bib
    assert "@article{evil" not in bib


def test_render_latex_bundle_cjk_uses_ctex_and_xelatex():
    bundle = render_latex_bundle("## 引言\n\n中文正文。", [])
    assert "\\usepackage{ctex}" in bundle["tex"]
    assert "\\usepackage[utf8]{inputenc}" not in bundle["tex"]
    assert bundle["engine"] == "xelatex"
    ascii_bundle = render_latex_bundle(
        "Hello [cite:p1]", [{"paper_key": "p1", "title": "T"}]
    )
    assert ascii_bundle["engine"] == "pdflatex"
    assert "\\usepackage[utf8]{inputenc}" in ascii_bundle["tex"]
