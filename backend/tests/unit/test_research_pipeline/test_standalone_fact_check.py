"""单环节 fact-check 端点测试。"""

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

STANDALONE = "/api/v1/research-pipeline/standalone/fact-check"


def _client(store: MemoryArtifactStore, responder):
    app = FastAPI()
    app.include_router(
        create_research_pipeline_router(
            store=StateStore(),
            artifact_store=store,
            llm_provider=lambda: responder,
        )
    )
    return TestClient(app)


def _seed_passport(store: MemoryArtifactStore, tmp_path, project_id="proj-1"):
    run_dir = tmp_path / "passport"
    run_dir.mkdir()
    papers = [
        {
            "paper_key": "p1",
            "title": "LLM Hallucination Survey",
            "authors": ["Alice Zhang"],
            "year": "2024",
            "abstract": "大语言模型在长文本任务上容易产生事实性幻觉，需要检测方法。",
        }
    ]
    (run_dir / "papers.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in papers) + "\n",
        encoding="utf-8",
    )
    asyncio.run(
        store.record(
            project_id=project_id,
            stage="literature",
            kind="passport",
            path=str(run_dir) + ".zip",
        )
    )


def test_fact_check_without_project_is_unverifiable():
    calls = []

    async def llm(prompt: str) -> str:
        calls.append(prompt)
        return "{}"

    client = _client(MemoryArtifactStore(), llm)
    resp = client.post(STANDALONE, json={"draft": "大语言模型会产生幻觉现象。"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert calls == []
    assert data["summary"]["unverifiable"] == 1
    assert data["paper_count"] == 0
    assert len(data["claims"]) == 1
    assert data["claims"][0]["claim"] == "大语言模型会产生幻觉现象。"
    basis = data["claims"][0]["basis"]
    assert "llm_error" not in basis
    assert "parse_error" not in basis


def test_fact_check_with_passport_and_llm_judges_and_filters(tmp_path):
    store = MemoryArtifactStore()
    _seed_passport(store, tmp_path)

    async def llm(prompt: str) -> str:
        assert "事实性幻觉" in prompt
        return json.dumps(
            {
                "verdict": "supported",
                "basis": "文献摘要明确支持",
                "correction": "",
                "sources": ["p1", "ghost"],
            },
            ensure_ascii=False,
        )

    client = _client(store, llm)
    resp = client.post(
        STANDALONE,
        json={"draft": "大语言模型会产生幻觉现象。", "project_id": "proj-1"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    item = data["claims"][0]
    assert item["verdict"] == "supported"
    assert item["sources"] == ["p1"]
    assert data["paper_count"] == 1
    assert data["summary"]["supported"] == 1


def test_fact_check_rejects_bad_input():
    async def llm(prompt: str) -> str:
        return "{}"

    client = _client(MemoryArtifactStore(), llm)
    empty = client.post(STANDALONE, json={"draft": "   "})
    assert empty.status_code == 400
    too_many = client.post(STANDALONE, json={"draft": "正文", "max_claims": 99})
    assert too_many.status_code == 400


def test_fact_check_llm_unavailable_503():
    def _provider():
        raise RuntimeError("未配置模型")

    app = FastAPI()
    app.include_router(
        create_research_pipeline_router(
            store=StateStore(),
            artifact_store=MemoryArtifactStore(),
            llm_provider=_provider,
        )
    )
    client = TestClient(app)
    resp = client.post(STANDALONE, json={"draft": "大语言模型会产生幻觉现象。"})
    assert resp.status_code == 503
