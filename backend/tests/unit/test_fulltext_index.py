# ruff: noqa: UP006, UP007, UP035, UP045
"""fulltext_index 测试：分块 / 来源收集 / 索引 / 混合检索 / 缓存 / fail-open。"""
from __future__ import annotations

import os
from pathlib import Path

from backend.literature.fulltext_index import (
    build_fulltext_index,
    chunk_text,
    collect_sources,
    ensure_passport_index,
    extract_documents,
    locate_run_dir,
    search_fulltext,
)


def _paper(key, title, fulltext_path=None):
    return {"paper_key": key, "title": title, "fulltext_path": fulltext_path}


def test_locate_run_dir_from_passport_export_and_run(tmp_path):
    run = tmp_path / "run-1"
    passport = run / "export" / "passport"
    passport.mkdir(parents=True)
    # 生产护照目录自带 papers.jsonl + manifest.json —— 不能被误认成 run 目录
    (passport / "papers.jsonl").write_text("", encoding="utf-8")
    (passport / "manifest.json").write_text("{}", encoding="utf-8")
    (run / "pdf").mkdir()
    assert locate_run_dir(passport) == run
    assert locate_run_dir(run / "export") == run
    assert locate_run_dir(run) == run
    assert locate_run_dir(tmp_path / "nope") is None
    assert locate_run_dir(tmp_path) is None


def test_chunk_text_merges_paragraphs_and_slides_long_ones():
    assert chunk_text("甲。\n\n乙。", chunk_chars=100) == ["甲。\n\n乙。"]
    chunks = chunk_text("字" * 30, chunk_chars=20, overlap=5)
    assert len(chunks) == 2
    assert chunks[0] == "字" * 20
    assert chunks[1] == "字" * 15
    assert chunk_text("", chunk_chars=20) == []
    assert chunk_text("  \n\t ", chunk_chars=20) == []


def test_collect_sources_prefers_fulltext_path_and_maps_pdf_titles(tmp_path):
    run = tmp_path / "run"
    (run / "pdf").mkdir(parents=True)
    extracted = run / "extracted"
    extracted.mkdir()
    explicit = extracted / "explicit.txt"
    explicit.write_text("x", encoding="utf-8")
    (run / "pdf" / "检索增强生成综述-2024.pdf").write_bytes(b"%PDF-1.4")
    (run / "pdf" / "unknown.pdf").write_bytes(b"%PDF-1.4")
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    papers = [
        _paper("p1", "甲研究", fulltext_path=str(explicit)),
        _paper("p2", "检索增强生成综述"),
        _paper("p3", "乙研究", fulltext_path=str(outside)),  # run 目录外 → 拒绝
    ]
    sources = collect_sources(papers, run)
    keys = [key for key, _ in sources]
    assert "p1" in keys  # fulltext_path 优先（run 目录内）
    assert "p2" in keys  # PDF 文件名匹配标题
    assert "p3" not in keys  # 越界 fulltext_path 被拒
    assert None in keys  # 未匹配文件保留无 key
    paths = [Path(path) for _, path in sources]
    assert len(paths) == len(set(paths))  # 无重复


def test_extract_documents_uses_injected_extractor(tmp_path):
    target = tmp_path / "a.pdf"
    target.write_bytes(b"x")
    sources = [("p1", target)]
    docs = extract_documents(
        sources, extractor=lambda path: "检索增强。" if path == target else ""
    )
    assert docs == [("p1", "检索增强。", str(target))]

    def _boom(_path):
        raise RuntimeError("boom")

    assert extract_documents(sources, extractor=_boom) == []


def test_build_and_search_fts_chinese_bigram(tmp_path):
    db = tmp_path / "idx.sqlite3"
    build_fulltext_index(
        db,
        [
            ("p1", "检索增强生成可以降低幻觉率。", "s1"),
            ("p2", "蛋白质折叠的分子动力学。", "s2"),
        ],
    )
    hits = search_fulltext(db, "检索增强", top_k=3)
    assert hits
    assert hits[0].paper_key == "p1"
    assert "检索增强" in hits[0].text


def _fake_embedder(texts):
    vectors = []
    for text in texts:
        vectors.append(
            [
                1.0 if ("alpha" in text or "检索" in text) else 0.0,
                1.0 if "beta" in text else 0.0,
            ]
        )
    return vectors


def test_vector_channel_contributes_when_embedder_given(tmp_path):
    db = tmp_path / "idx.sqlite3"
    build_fulltext_index(
        db,
        [("p1", "alpha 通道证据。", "s1"), ("p2", "beta 通道证据。", "s2")],
        embedder=_fake_embedder,
        embed_model="fake",
    )
    hits = search_fulltext(db, "alpha", top_k=2, embedder=_fake_embedder)
    assert hits
    assert hits[0].paper_key == "p1"
    # 仅向量能命中：查询词不在任何片段文本里（fake embedder 仍给出相关向量）
    vector_only = search_fulltext(db, "检索", top_k=2, embedder=_fake_embedder)
    assert vector_only
    assert vector_only[0].paper_key == "p1"


def test_search_missing_or_corrupt_index_returns_empty(tmp_path):
    assert search_fulltext(tmp_path / "missing.sqlite3", "查询") == []
    bad = tmp_path / "bad.sqlite3"
    bad.write_text("not a database", encoding="utf-8")
    assert search_fulltext(bad, "查询") == []


def test_ensure_index_reuses_cache_and_rebuilds_on_change(tmp_path):
    run = tmp_path / "run"
    (run / "pdf").mkdir(parents=True)
    passport = run / "export" / "passport"
    passport.mkdir(parents=True)
    pdf = run / "pdf" / "T.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    papers = [{"paper_key": "p1", "title": "T"}]
    calls = {"count": 0}

    def _extractor(_path):
        calls["count"] += 1
        return "检索增强。"

    root = tmp_path / "index-root"
    first = ensure_passport_index(
        passport, papers, extractor=_extractor, index_root=root
    )
    assert first is not None
    assert calls["count"] == 1

    second = ensure_passport_index(
        passport, papers, extractor=_extractor, index_root=root
    )
    assert second == first
    assert calls["count"] == 1  # 命中缓存，不再抽取

    os.utime(pdf, (1_700_000_000, 1_700_000_000))
    third = ensure_passport_index(
        passport, papers, extractor=_extractor, index_root=root
    )
    assert third == first
    assert calls["count"] == 2  # manifest 变化 → 重建


def test_ensure_index_caches_even_when_some_pdfs_fail_extraction(tmp_path):
    """部分 PDF 抽取失败不应让缓存永远失效（manifest 基于全部来源）。"""
    run = tmp_path / "run"
    (run / "pdf").mkdir(parents=True)
    passport = run / "export" / "passport"
    passport.mkdir(parents=True)
    (passport / "papers.jsonl").write_text("", encoding="utf-8")
    (passport / "manifest.json").write_text("{}", encoding="utf-8")
    good = run / "pdf" / "good.pdf"
    bad = run / "pdf" / "bad.pdf"
    good.write_bytes(b"%PDF-1.4")
    bad.write_bytes(b"%PDF-1.4")
    calls = {"count": 0}

    def _extractor(path):
        calls["count"] += 1
        if path == bad:
            raise RuntimeError("corrupt")
        return "检索增强。"

    root = tmp_path / "index-root"
    first = ensure_passport_index(
        passport, [], extractor=_extractor, index_root=root
    )
    assert first is not None
    assert calls["count"] == 2

    second = ensure_passport_index(
        passport, [], extractor=_extractor, index_root=root
    )
    assert second == first
    assert calls["count"] == 2  # 缓存命中：失败的 PDF 不会导致重复抽取


def test_search_special_characters_is_safe(tmp_path):
    db = tmp_path / "idx.sqlite3"
    build_fulltext_index(db, [("p1", "alpha beta 检索增强。", "s1")])
    for query in ["alpha OR beta*", '"quoted" -dash (paren)', "and or not", "???"]:
        assert isinstance(search_fulltext(db, query), list)


def test_ensure_index_without_sources_returns_none(tmp_path):
    passport = tmp_path / "run" / "export" / "passport"
    passport.mkdir(parents=True)
    assert (
        ensure_passport_index(passport, [], index_root=tmp_path / "root") is None
    )
