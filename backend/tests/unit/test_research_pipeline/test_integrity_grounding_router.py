"""integrity-check 引用接地（护照文献池）路由测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.research_pipeline.artifacts import MemoryArtifactStore
from backend.research_pipeline.router import (
    StateStore,
    create_research_pipeline_router,
)

BASE = "/api/v1/research-pipeline"


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(
        create_research_pipeline_router(
            store=StateStore(),
            artifact_store=MemoryArtifactStore(),
        )
    )
    return TestClient(app)


def _init(client: TestClient, project_id: str = "p1") -> None:
    resp = client.post(f"{BASE}/init", json={"project_id": project_id})
    assert resp.status_code == 200, resp.text


def _seed_passport(client: TestClient, workspace: Path) -> Path:
    run_dir = workspace / ".sage" / "literature_runs" / "run-1" / "export" / "passport"
    run_dir.mkdir(parents=True)
    papers = [
        {"paper_key": "p1", "title": "Paper 1", "authors": []},
        {"paper_key": "p2", "title": "Paper 2", "authors": []},
    ]
    (run_dir / "papers.jsonl").write_text(
        "\n".join(json.dumps(row) for row in papers) + "\n", encoding="utf-8"
    )
    resp = client.post(
        f"{BASE}/p1/artifacts",
        json={
            "stage": "literature",
            "kind": "passport",
            "path": str(run_dir) + ".zip",  # 记录 zip 路径，接地时去后缀读目录
        },
    )
    assert resp.status_code == 200, resp.text
    return run_dir


def _check(client: TestClient, body: dict):
    return client.post(
        f"{BASE}/p1/integrity-check",
        json={"paper_content": "草稿正文", "stage": "pre_integrity", **body},
    )


def test_without_passport_skips_grounding(client):
    _init(client)
    resp = _check(client, {})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["grounding"] is None
    # 无 LLM judge → 7 模式 SUSPECTED → 待人工裁定（不静默通过）
    assert data["passed"] is False
    assert data["pending_count"] == 6
    assert data["report_id"]


def test_grounding_checks_known_citations(client, tmp_path):
    _init(client)
    _seed_passport(client, tmp_path)

    resp = _check(client, {"paper_content": "正文引用 [cite:p1] 与 [cite:p2]。"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    grounding = data["grounding"]
    assert grounding == {"checked": True, "paper_count": 2, "unknown_keys": []}
    # 引用接地通过（无 unknown key）且无 FAIL；但无 LLM judge → SUSPECTED 待裁定
    assert data["failure_count"] == 0
    assert data["pending_count"] == 6
    assert data["passed"] is False


def test_grounding_blocks_unknown_citations(client, tmp_path):
    _init(client)
    _seed_passport(client, tmp_path)

    resp = _check(client, {"paper_content": "正文引用 [cite:ghost]。"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["grounding"]["unknown_keys"] == ["ghost"]
    assert data["passed"] is False


def test_grounding_can_be_disabled(client, tmp_path):
    _init(client)
    _seed_passport(client, tmp_path)

    resp = _check(
        client,
        {"paper_content": "正文引用 [cite:ghost]。", "ground_with_passport": False},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["grounding"] is None


def test_llm_provider_unavailable_returns_503():
    """LLM 不可用时 fail-fast，避免 7 模式全 SUSPECTED 的空洞「通过」。"""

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
    _init(client)

    resp = _check(client, {})
    assert resp.status_code == 503
    assert "LLM" in resp.json()["detail"]
