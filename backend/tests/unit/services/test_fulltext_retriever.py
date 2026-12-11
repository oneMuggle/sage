# ruff: noqa: UP006, UP007, UP035, UP045
"""fulltext_retriever 服务层测试：过滤 / fail-open / 超时 / 默认 embedder。"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

from backend.services import fulltext_retriever


def _make_run(tmp_path: Path) -> Path:
    run = tmp_path / "run"
    (run / "pdf").mkdir(parents=True)
    passport = run / "export" / "passport"
    passport.mkdir(parents=True)
    (run / "pdf" / "RAG Survey.pdf").write_bytes(b"%PDF-1.4")
    return passport


def _extractor(_path):
    return "检索增强生成可以降低幻觉率。"


def test_retrieve_returns_hits_and_filters_allowed_keys(tmp_path):
    passport = _make_run(tmp_path)
    papers = [{"paper_key": "p1", "title": "RAG Survey"}]
    hits = fulltext_retriever.retrieve(
        passport,
        papers,
        "检索增强",
        extractor=_extractor,
        embedder=None,
        index_root=tmp_path / "root",
    )
    assert hits
    assert hits[0].paper_key == "p1"

    other_keys = fulltext_retriever.retrieve(
        passport,
        papers,
        "检索增强",
        allowed_keys={"p2"},
        extractor=_extractor,
        embedder=None,
        index_root=tmp_path / "root",
    )
    assert other_keys == []


def test_retrieve_without_pdf_returns_empty(tmp_path):
    passport = tmp_path / "run" / "export" / "passport"
    passport.mkdir(parents=True)
    hits = fulltext_retriever.retrieve(
        passport, [], "查询", extractor=_extractor, embedder=None
    )
    assert hits == []


def test_default_embedder_none_without_config(monkeypatch):
    monkeypatch.setattr(fulltext_retriever, "_embedding_config", lambda: None)
    assert fulltext_retriever.default_embedder() is None


def test_default_embedder_builds_callable_with_config(monkeypatch):
    monkeypatch.setattr(
        fulltext_retriever,
        "_embedding_config",
        lambda: {"base_url": "http://embed.local", "api_key": "k", "model": "m"},
    )
    embedder = fulltext_retriever.default_embedder()
    assert callable(embedder)


def test_aretrieve_times_out_to_empty(monkeypatch):
    monkeypatch.setenv("SAGE_GROUNDING_RETRIEVE_TIMEOUT", "0.05")

    def _slow(*_args, **_kwargs):
        time.sleep(0.5)
        return ["hit"]

    monkeypatch.setattr(fulltext_retriever, "retrieve", _slow)
    result = asyncio.run(fulltext_retriever.aretrieve("/nope", [], "查询"))
    assert result == []


def test_aretrieve_swallows_errors(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(fulltext_retriever, "retrieve", _boom)
    result = asyncio.run(fulltext_retriever.aretrieve("/nope", [], "查询"))
    assert result == []
