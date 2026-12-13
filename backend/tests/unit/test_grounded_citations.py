"""答案级引用接地纯函数单测（P2-4，2026-12-12）。"""
import json

from backend.chat.grounded_citations import (
    MAX_UNKNOWN_URLS,
    build_citation_client_meta,
    extract_citations,
    normalize_citation_url,
    verify_answer_citations,
)


def _web(url: str, title: str = "") -> dict:
    return {"kind": "web", "url": url, "title": title, "snippet": ""}


def test_normalize_citation_url():
    assert normalize_citation_url("https://x.example/page/") == "https://x.example/page"
    assert normalize_citation_url("https://x.example/page#sec") == "https://x.example/page"
    # query 保留（通常选择不同内容）
    assert normalize_citation_url("https://x.example/s?q=1") == "https://x.example/s?q=1"
    assert normalize_citation_url("ftp://x.example/a") is None
    assert normalize_citation_url(None) is None
    assert normalize_citation_url(123) is None


def test_extract_citations_markdown_and_bare():
    prose = (
        "按 [报告](https://a.example/r1) 所述，销量增长。\n"
        "另见 https://b.example/p2。重复 https://a.example/r1/ 不再计。"
    )
    assert extract_citations(prose) == [
        "https://a.example/r1",
        "https://b.example/p2",
    ]


def test_verify_requires_web_sources():
    assert verify_answer_citations("", [_web("https://a.example")]) is None
    assert verify_answer_citations("有效答案内容在此。", []) is None
    assert (
        verify_answer_citations("有效答案内容在此。", [{"kind": "wiki", "path": "/w/a"}])
        is None
    )


def test_verify_registered_and_unknown_citations():
    sources = [_web("https://a.example/r1/"), _web("https://b.example/r2")]
    answer = (
        "第一句引用已登记来源 https://a.example/r1 。\n"
        "第二句引用未登记来源 https://c.example/ghost 。\n"
        "第三句标注了 [unverified] 的推测。\n"
        "第四句没有任何标注的普通陈述。"
    )
    report = verify_answer_citations(answer, sources, now_ms=42)
    assert report is not None
    assert report["at"] == 42
    assert report["registered_count"] == 2
    assert report["cited_count"] == 1
    assert report["unknown_citations"] == ["https://c.example/ghost"]
    assert len(report["unknown_citations"]) <= MAX_UNKNOWN_URLS
    assert report["unverified_count"] == 1
    assert report["sentences"] == 4
    assert report["covered"] == 2
    assert report["coverage"] == 0.5
    assert any("未检索" in warning for warning in report["warnings"])


def test_verify_ignores_fenced_code_urls():
    sources = [_web("https://a.example/r1")]
    answer = "正文引用 https://a.example/r1 。\n```\ncurl https://ghost.example/api\n```\n"
    report = verify_answer_citations(answer, sources)
    assert report is not None
    assert report["unknown_citations"] == []
    assert report["cited_count"] == 1


def test_verify_over_cited_and_min_coverage_warning():
    sources = [_web("https://a.example")]
    answer = (
        "一句同时引用 https://a.example 、https://b.example 、"
        "https://c.example 、https://d.example 四个来源。\n"
        "另一句完全没有引用。"
    )
    report = verify_answer_citations(answer, sources, min_coverage=0.9)
    assert report is not None
    assert report["over_cited"] == 1
    assert report["coverage"] == 0.5
    assert any("覆盖率" in warning for warning in report["warnings"])
    assert any("超过" in warning for warning in report["warnings"])


def test_verify_tolerates_malformed_sources():
    sources = [
        None,
        "not-a-dict",
        {"kind": "web", "url": None},
        {"kind": "web", "url": "ftp://bad"},
        _web("https://ok.example/a"),
        {"kind": "tool", "server": "x", "tool": "y"},
    ]
    report = verify_answer_citations("引用 https://ok.example/a 完成。", sources)
    assert report is not None
    assert report["registered_count"] == 1
    assert report["cited_count"] == 1


def test_bare_url_trailing_period_does_not_swallow_boundary():
    """评审 MEDIUM：裸 URL 尾随句号不得吞掉句边界（防 coverage 虚高）。"""
    sources = [_web("https://a.example")]
    answer = "See https://a.example. This claim has no support at all."
    report = verify_answer_citations(answer, sources)
    assert report is not None
    assert report["sentences"] == 2
    assert report["covered"] == 1
    assert report["coverage"] == 0.5


def test_unverified_short_sentence_counts():
    """[unverified] 短句（<4 词）也算实质句与已声明句。"""
    report = verify_answer_citations("[unverified] Yes.", [_web("https://a.example")])
    assert report is not None
    assert report["sentences"] == 1
    assert report["unverified_count"] == 1
    assert report["covered"] == 1


def test_comma_separated_bare_urls_are_split():
    assert extract_citations(
        "见 https://a.example/r1,https://b.example/r2 两处。"
    ) == ["https://a.example/r1", "https://b.example/r2"]


def test_markdown_link_with_nested_parens():
    assert extract_citations("[x](https://a.example/A_(b)) 参考") == [
        "https://a.example/A_(b)"
    ]


def test_build_citation_client_meta_merges_scout_payload():
    scout = json.dumps({"scout_facts": {"facts": [{"text": "f"}]}})
    report, meta = build_citation_client_meta(
        "引用 https://a.example 完成。", [_web("https://a.example")], scout
    )
    assert report is not None
    assert meta is not None
    data = json.loads(meta)
    assert "scout_facts" in data
    assert data["citation_report"]["cited_count"] == 1


def test_build_citation_client_meta_passthrough_without_report():
    scout = json.dumps({"scout_facts": {}})
    report, meta = build_citation_client_meta("无来源的纯知识回答。", [], scout)
    assert report is None
    assert meta == scout
