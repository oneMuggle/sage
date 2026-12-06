"""peer-review 证据绑定（护照文献池）路由测试。"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.peer_review.router import create_peer_review_router
from backend.research_pipeline.artifacts import MemoryArtifactStore

BASE = "/api/v1/peer-review"
PAPER = "实验设置：我们在三个数据集上对比基线方法。结果见表2，准确率提升3.1%。"

_FINDING = (
    "[MAJOR] 缺少对照 | 未说明对照设置（见 [cite:{key}]） | 补充对照 | 第3节 | "
    "三个数据集上对比基线方法\n"
)


def _make_llm(cite_key: str):
    async def llm(prompt: str) -> str:
        return "SUMMARY: 总体可接受\n" + _FINDING.format(key=cite_key)

    return llm


def _seed_passport(store: MemoryArtifactStore, tmp_path) -> None:
    run_dir = tmp_path / "passport"
    run_dir.mkdir()
    papers = [
        {"paper_key": "p1", "title": "Paper 1", "authors": []},
        {"paper_key": "p2", "title": "Paper 2", "authors": []},
    ]
    (run_dir / "papers.jsonl").write_text(
        "\n".join(json.dumps(row) for row in papers) + "\n", encoding="utf-8"
    )
    asyncio.run(
        store.record(
            project_id="proj-1",
            stage="literature",
            kind="passport",
            path=str(run_dir) + ".zip",
        )
    )


@pytest.fixture()
def client_factory():
    def make(store: MemoryArtifactStore, cite_key: str) -> TestClient:
        app = FastAPI()
        app.include_router(
            create_peer_review_router(
                llm_provider=lambda: _make_llm(cite_key),
                artifact_store=store,
            )
        )
        return TestClient(app)

    return make


def _run(client: TestClient, **overrides):
    body = {
        "project_id": "proj-1",
        "paper_title": "T",
        "paper_content": PAPER,
        **overrides,
    }
    resp = client.post(f"{BASE}/run", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_known_cite_key_is_bound(client_factory, tmp_path):
    store = MemoryArtifactStore()
    _seed_passport(store, tmp_path)
    data = _run(client_factory(store, "p1"))
    assert data["grounding"] == {"checked": True, "paper_count": 2, "unbound_count": 0}
    finding = data["reviewer_reports"][0]["findings"][0]
    assert finding["evidence_ok"] is True
    assert finding["evidence"] == "三个数据集上对比基线方法"
    report = data["reviewer_reports"][0]
    assert report["bound_count"] == 1
    assert report["unbound_count"] == 0


def test_unknown_cite_key_is_unbound(client_factory, tmp_path):
    store = MemoryArtifactStore()
    _seed_passport(store, tmp_path)
    data = _run(client_factory(store, "ghost"))
    assert data["grounding"]["checked"] is True
    assert data["grounding"]["unbound_count"] == 3
    assert data["reviewer_reports"][0]["findings"][0]["evidence_ok"] is False


def test_ground_with_passport_false_skips_literature_checks(client_factory, tmp_path):
    store = MemoryArtifactStore()
    _seed_passport(store, tmp_path)
    data = _run(client_factory(store, "ghost"), ground_with_passport=False)
    assert data["grounding"] == {"checked": False, "paper_count": 0, "unbound_count": 0}
    # 逐字证据仍被校验（quote 存在于稿件 → 绑定）
    assert data["reviewer_reports"][0]["findings"][0]["evidence_ok"] is True


def test_no_passport_still_quotes_bound(client_factory):
    data = _run(client_factory(MemoryArtifactStore(), "ghost"))
    assert data["grounding"] == {"checked": False, "paper_count": 0, "unbound_count": 0}
    assert data["reviewer_reports"][0]["findings"][0]["evidence_ok"] is True
