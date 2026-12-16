"""单环节独立模式路由测试：standalone integrity-check / citation-check。

核心不变量：不初始化流水线也能运行（不依赖流水线状态）；路由不被
``/{project_id}/integrity-check`` 抢先匹配；文献池接地来自项目最新护照。
"""

from __future__ import annotations

import asyncio
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.research_pipeline.artifacts import MemoryArtifactStore
from backend.research_pipeline.router import (
    StateStore,
    create_research_pipeline_router,
)

BASE = "/api/v1/research-pipeline"
STANDALONE = f"{BASE}/standalone"


async def _pass_llm(prompt: str) -> str:
    return json.dumps({"verdict": "PASS", "reasoning": "ok"}, ensure_ascii=False)


def _client(store: MemoryArtifactStore, llm_provider=None) -> TestClient:
    app = FastAPI()
    app.include_router(
        create_research_pipeline_router(
            store=StateStore(),
            artifact_store=store,
            llm_provider=llm_provider or (lambda: _pass_llm),
        )
    )
    return TestClient(app)


def _seed_passport(store: MemoryArtifactStore, tmp_path, project_id: str = "proj-1") -> None:
    run_dir = tmp_path / "passport"
    run_dir.mkdir()
    papers = [
        {"paper_key": "p1", "title": "Paper 1", "authors": ["Alice Zhang"], "year": "2020"},
        {"paper_key": "p2", "title": "Paper 2", "authors": ["Bob Li"], "year": "2021"},
    ]
    (run_dir / "papers.jsonl").write_text(
        "\n".join(json.dumps(row) for row in papers) + "\n", encoding="utf-8"
    )
    asyncio.run(
        store.record(
            project_id=project_id,
            stage="literature",
            kind="passport",
            path=str(run_dir) + ".zip",
        )
    )


# ── standalone integrity-check ─────────────────────────────────────────────


def test_standalone_integrity_check_works_without_pipeline_init():
    """未初始化流水线也能跑；同时守卫 standalone 路由不被 /{project_id} 抢先匹配。"""
    client = _client(MemoryArtifactStore())
    resp = client.post(
        f"{STANDALONE}/integrity-check",
        json={"paper_content": "稿子正文内容，包含方法与结果。"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["passed"] is True
    assert len(data["results"]) == 7
    assert data["grounding"] is None


def test_standalone_integrity_check_grounds_with_project_passport(tmp_path):
    store = MemoryArtifactStore()
    _seed_passport(store, tmp_path)
    client = _client(store)

    resp = client.post(
        f"{STANDALONE}/integrity-check",
        json={
            "paper_content": "正文引用 [cite:ghost]。",
            "project_id": "proj-1",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["grounding"] == {
        "checked": True,
        "paper_count": 2,
        "unknown_keys": ["ghost"],
    }
    assert data["passed"] is False


def test_standalone_integrity_check_grounding_disabled(tmp_path):
    store = MemoryArtifactStore()
    _seed_passport(store, tmp_path)
    client = _client(store)

    resp = client.post(
        f"{STANDALONE}/integrity-check",
        json={
            "paper_content": "正文引用 [cite:p1]。",
            "project_id": "proj-1",
            "ground_with_passport": False,
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["grounding"] is None


def test_standalone_integrity_check_rejects_empty_content():
    client = _client(MemoryArtifactStore())
    resp = client.post(f"{STANDALONE}/integrity-check", json={"paper_content": "  "})
    assert resp.status_code == 400


def test_standalone_integrity_check_llm_unavailable_503():
    def _provider():
        raise RuntimeError("未配置模型")

    client = _client(MemoryArtifactStore(), llm_provider=_provider)
    resp = client.post(
        f"{STANDALONE}/integrity-check", json={"paper_content": "正文"}
    )
    assert resp.status_code == 503
    assert "LLM" in resp.json()["detail"]


# ── standalone citation-check ──────────────────────────────────────────────


def test_standalone_citation_check_without_pool():
    client = _client(MemoryArtifactStore())
    resp = client.post(
        f"{STANDALONE}/citation-check",
        json={"draft": "正文 [cite:p1] 与 [cite:ghost] 和 [cite:p1]。"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["checked"] is False
    assert data["style"] == "apa"
    assert data["paper_count"] == 0
    assert data["citation_count"] == 3
    assert data["cited_keys"] == ["p1", "ghost"]
    assert data["unknown_keys"] == []
    assert data["uncited_keys"] == []
    assert data["references"] == []


def test_standalone_citation_check_with_project_passport(tmp_path):
    store = MemoryArtifactStore()
    _seed_passport(store, tmp_path)
    client = _client(store)

    resp = client.post(
        f"{STANDALONE}/citation-check",
        json={
            "draft": "正文 [cite:p1] 与 [cite:ghost]。",
            "project_id": "proj-1",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["checked"] is True
    assert data["paper_count"] == 2
    assert data["citation_count"] == 2
    assert data["cited_keys"] == ["p1"]
    assert data["unknown_keys"] == ["ghost"]
    assert data["uncited_keys"] == ["p2"]
    assert len(data["references"]) == 1
    assert "Paper 1" in data["references"][0]


def test_standalone_citation_check_ieee_style(tmp_path):
    store = MemoryArtifactStore()
    _seed_passport(store, tmp_path)
    client = _client(store)

    resp = client.post(
        f"{STANDALONE}/citation-check",
        json={
            "draft": "[cite:p2] 与 [cite:p1]",
            "project_id": "proj-1",
            "style": "ieee",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["style"] == "ieee"
    assert data["cited_keys"] == ["p2", "p1"]
    assert data["references"][0].startswith("[1]")


def test_standalone_citation_check_rejects_bad_input():
    client = _client(MemoryArtifactStore())
    empty = client.post(f"{STANDALONE}/citation-check", json={"draft": "   "})
    assert empty.status_code == 400
    bad_style = client.post(
        f"{STANDALONE}/citation-check", json={"draft": "正文", "style": "mla"}
    )
    assert bad_style.status_code == 400


def test_standalone_citation_check_needs_no_llm():
    """不注入 llm_provider 的默认路由：citation-check 是确定性检查，不得依赖 LLM。"""
    app = FastAPI()
    app.include_router(
        create_research_pipeline_router(
            store=StateStore(), artifact_store=MemoryArtifactStore()
        )
    )
    client = TestClient(app)
    resp = client.post(f"{STANDALONE}/citation-check", json={"draft": "[cite:x]"})
    assert resp.status_code == 200, resp.text
