# ruff: noqa: UP006, UP007, UP035, UP045
"""审稿证据摘录：提示词注入 + 路由装载护照语料。"""
from __future__ import annotations

import asyncio
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.peer_review.models import ReviewerRole
from backend.peer_review.reviewers import run_reviewer
from backend.peer_review.router import create_peer_review_router
from backend.research_pipeline.artifacts import (
    MemoryArtifactStore,
    passport_corpus,
    passport_root,
)


def _make_llm(captured):
    async def llm(prompt: str) -> str:
        captured.append(prompt)
        return "SUMMARY: ok\n[MINOR] 小问题 | 详情 | 建议 | 位置 | 证据\n"

    return llm


def test_run_reviewer_injects_digest():
    captured = []
    digest = "- [claim:supported] RAG 降低幻觉率（引用键：p1）\n- [p1] 检索增强生成综述。"
    asyncio.run(
        run_reviewer(
            ReviewerRole.DOMAIN,
            "论文内容：我们在三个数据集上评估。",
            _make_llm(captured),
            evidence_digest=digest,
        )
    )
    assert digest in captured[0]
    assert "文献证据摘录" in captured[0]


def test_run_reviewer_without_digest_renders_placeholder():
    captured = []
    asyncio.run(run_reviewer(ReviewerRole.METHODOLOGY, "正文", _make_llm(captured)))
    assert "（未提供）" in captured[0]


def test_passport_corpus_reads_papers_and_claims(tmp_path):
    run_dir = tmp_path / "passport"
    run_dir.mkdir()
    (run_dir / "papers.jsonl").write_text(
        json.dumps({"paper_key": "p1", "title": "T", "abstract": "摘要。"}) + "\n",
        encoding="utf-8",
    )
    (run_dir / "claims.jsonl").write_text(
        json.dumps({"text": "主张。", "verdict": "supported"}) + "\n",
        encoding="utf-8",
    )
    store = MemoryArtifactStore()
    asyncio.run(
        store.record(
            project_id="proj-1",
            stage="literature",
            kind="passport",
            path=str(run_dir) + ".zip",
        )
    )
    papers, claims = asyncio.run(passport_corpus(store, "proj-1"))
    assert papers
    assert papers[0]["paper_key"] == "p1"
    assert claims
    assert claims[0]["verdict"] == "supported"


def test_passport_root_returns_dir(tmp_path):
    run_dir = tmp_path / "passport"
    run_dir.mkdir()
    store = MemoryArtifactStore()
    asyncio.run(
        store.record(
            project_id="proj-1",
            stage="literature",
            kind="passport",
            path=str(run_dir) + ".zip",
        )
    )
    root = asyncio.run(passport_root(store, "proj-1"))
    assert root == run_dir
    assert asyncio.run(passport_root(store, "missing")) is None


def test_router_digest_includes_fulltext_hits(tmp_path, monkeypatch):
    from backend.literature.fulltext_index import FulltextHit
    from backend.services import fulltext_retriever

    captured = []
    run_dir = tmp_path / "passport"
    run_dir.mkdir()
    (run_dir / "papers.jsonl").write_text(
        json.dumps({"paper_key": "p1", "title": "T", "abstract": "摘要。"}) + "\n",
        encoding="utf-8",
    )
    store = MemoryArtifactStore()
    asyncio.run(
        store.record(
            project_id="proj-1",
            stage="literature",
            kind="passport",
            path=str(run_dir) + ".zip",
        )
    )

    async def _fake_aretrieve(*_args, **_kwargs):
        return [FulltextHit(paper_key="p1", text="全文通道命中片段。", score=0.9)]

    monkeypatch.setattr(fulltext_retriever, "aretrieve", _fake_aretrieve)
    app = FastAPI()
    app.include_router(
        create_peer_review_router(
            llm_provider=lambda: _make_llm(captured), artifact_store=store
        )
    )
    client = TestClient(app)
    resp = client.post(
        "/api/v1/peer-review/run",
        json={
            "project_id": "proj-1",
            "paper_title": "T",
            "paper_content": "检索增强生成的评估。",
        },
    )
    assert resp.status_code == 200
    assert any(
        "全文通道命中片段" in prompt and "（全文）" in prompt for prompt in captured
    )


def test_router_digest_reaches_llm(tmp_path):
    captured = []
    run_dir = tmp_path / "passport"
    run_dir.mkdir()
    (run_dir / "papers.jsonl").write_text(
        json.dumps(
            {"paper_key": "p1", "title": "RAG 综述", "abstract": "检索增强生成。"}
        )
        + "\n",
        encoding="utf-8",
    )
    store = MemoryArtifactStore()
    asyncio.run(
        store.record(
            project_id="proj-1",
            stage="literature",
            kind="passport",
            path=str(run_dir) + ".zip",
        )
    )
    app = FastAPI()
    app.include_router(
        create_peer_review_router(
            llm_provider=lambda: _make_llm(captured), artifact_store=store
        )
    )
    client = TestClient(app)
    resp = client.post(
        "/api/v1/peer-review/run",
        json={
            "project_id": "proj-1",
            "paper_title": "T",
            "paper_content": "检索增强生成的评估。",
        },
    )
    assert resp.status_code == 200
    assert any(
        "文献证据摘录" in prompt and "[p1]" in prompt for prompt in captured
    )
