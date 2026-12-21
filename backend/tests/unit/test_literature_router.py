"""文献调研流水线 REST API 路由测试。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.literature.router import (
    create_literature_router,
    create_literature_sites_router,
)

BASE = "/api/v1/literature-runs"


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    app.include_router(create_literature_router())
    app.include_router(create_literature_sites_router())
    return TestClient(app)


def _ws(workspace: Path) -> dict:
    return {"workspace_path": str(workspace)}


def _create(client: TestClient, workspace: Path, topic: str = "LLM 幻觉检测") -> dict:
    resp = client.post(
        BASE,
        json={
            "workspace_path": str(workspace),
            "topic": topic,
            "site_id": "test-site",
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _run_dir(workspace: Path, run_id: str) -> Path:
    return workspace / ".sage" / "literature_runs" / run_id


def _confirm_scope(client: TestClient, workspace: Path, run_id: str) -> dict:
    resp = client.post(
        f"{BASE}/{run_id}/scope",
        json={"workspace_path": str(workspace), "answer": "范围：LLM 幻觉检测"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_create_requires_topic(client, workspace):
    resp = client.post(
        BASE, json={"workspace_path": str(workspace), "topic": "   "}
    )
    assert resp.status_code == 400


class _StubStore:
    def __init__(self, profiles):
        self._profiles = profiles

    def list_ids(self):
        return sorted(self._profiles)

    def discover(self):
        return dict(self._profiles)


def test_create_without_site_id_auto_selects_single_profile(
    client, workspace, monkeypatch
):
    site = SimpleNamespace(id="only-site", display_name="Only Site")
    monkeypatch.setattr(
        "backend.literature.router.get_default_store",
        lambda: _StubStore({"only-site": site}),
    )

    resp = client.post(
        BASE, json={"workspace_path": str(workspace), "topic": "题目"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["site_id"] == "only-site"


def test_create_without_site_id_without_profiles_returns_400(
    client, workspace, monkeypatch
):
    monkeypatch.setattr(
        "backend.literature.router.get_default_store", lambda: _StubStore({})
    )

    resp = client.post(
        BASE, json={"workspace_path": str(workspace), "topic": "题目"}
    )
    assert resp.status_code == 400
    assert "site_id 必填" in resp.json()["detail"]


def test_list_sites(client, monkeypatch):
    site_a = SimpleNamespace(id="site-a", display_name="Site A")
    site_b = SimpleNamespace(id="site-b", display_name="Site B")
    monkeypatch.setattr(
        "backend.literature.router.get_default_store",
        lambda: _StubStore({"site-b": site_b, "site-a": site_a}),
    )

    resp = client.get("/api/v1/literature-sites")
    assert resp.status_code == 200
    assert resp.json()["sites"] == [
        {"id": "site-a", "name": "Site A"},
        {"id": "site-b", "name": "Site B"},
    ]


def test_create_rejects_missing_workspace(client, tmp_path):
    resp = client.post(
        BASE,
        json={"workspace_path": str(tmp_path / "nope"), "topic": "T"},
    )
    assert resp.status_code == 400


def test_create_and_list(client, workspace):
    created = _create(client, workspace, "题目甲")
    _create(client, workspace, "题目乙")

    listed = client.get(BASE, params=_ws(workspace)).json()
    assert listed["skipped"] == 0
    ids = {row["run_id"] for row in listed["runs"]}
    assert created["run_id"] in ids
    assert len(ids) == 2
    assert all("updated_at" in row for row in listed["runs"])


def test_initial_next_is_scope_user_step(client, workspace):
    run = _create(client, workspace)
    status = client.get(f"{BASE}/{run['run_id']}", params=_ws(workspace)).json()
    assert status["papers"] == 0
    assert status["evidence"] == 0
    assert status["recovery"].get("stages") == {}
    assert status["lock"] == {"locked": False, "stale": False, "holder": None}
    assert status["stale_stages"] == []

    step = client.get(f"{BASE}/{run['run_id']}/next", params=_ws(workspace)).json()
    assert step["kind"] == "user_step"
    assert step["stage"] == "scope_confirm"


def test_scope_requires_answer(client, workspace):
    run = _create(client, workspace)
    resp = client.post(
        f"{BASE}/{run['run_id']}/scope",
        json={"workspace_path": str(workspace), "answer": "  "},
    )
    assert resp.status_code == 400


def test_scope_confirm_advances_to_search(client, workspace):
    run = _create(client, workspace)
    data = _confirm_scope(client, workspace, run["run_id"])

    step = data["step"]
    assert step["kind"] == "llm_step"
    assert step["stage"] == "search"
    assert step["prompt_path"] == "provenance/search/prompt.md"

    scope = json.loads(
        (_run_dir(workspace, run["run_id"]) / "scope.json").read_text(
            encoding="utf-8"
        )
    )
    assert scope["answer"] == "范围：LLM 幻觉检测"
    assert scope["source"] == "ui"
    assert scope["confirmed_at"]


def test_prepare_returns_request(client, workspace):
    run = _create(client, workspace)
    _confirm_scope(client, workspace, run["run_id"])

    resp = client.post(
        f"{BASE}/{run['run_id']}/prepare",
        json={"workspace_path": str(workspace), "stage": "search"},
    )
    assert resp.status_code == 200, resp.text
    request = resp.json()
    assert request["request_id"]
    assert request["stage"] == "search"
    assert "papers.jsonl" in request["expected_outputs"]
    assert request["prompt_path"]
    assert request["prompt_sha256"]


def test_record_rejects_bad_request_id(client, workspace):
    run = _create(client, workspace)
    _confirm_scope(client, workspace, run["run_id"])
    client.post(
        f"{BASE}/{run['run_id']}/prepare",
        json={"workspace_path": str(workspace), "stage": "search"},
    )

    resp = client.post(
        f"{BASE}/{run['run_id']}/record",
        json={
            "workspace_path": str(workspace),
            "stage": "search",
            "result": {"request_id": "bogus", "artifacts": {}},
        },
    )
    assert resp.status_code == 200, resp.text
    outcome = resp.json()
    assert outcome["ok"] is False
    assert outcome["code"] == "contract_rejected"
    assert outcome["findings"][0]["code"] == "request_id_mismatch"


def test_run_unknown_stage_returns_400(client, workspace):
    run = _create(client, workspace)
    resp = client.post(
        f"{BASE}/{run['run_id']}/run",
        json={"workspace_path": str(workspace), "stage": "nope"},
    )
    assert resp.status_code == 400


def test_unknown_run_returns_404(client, workspace):
    resp = client.get(f"{BASE}/missing-run", params=_ws(workspace))
    assert resp.status_code == 404


def test_run_id_traversal_rejected(client, workspace):
    resp = client.get(f"{BASE}/%2E%2E", params=_ws(workspace))
    assert resp.status_code == 400


def test_assemble_after_manual_artifacts(client, workspace):
    run = _create(client, workspace)
    run_dir = _run_dir(workspace, run["run_id"])
    (run_dir / "outline.json").write_text(
        json.dumps(
            {
                "title": "综述",
                "sections": [{"id": "intro", "title": "引言", "summary": "背景"}],
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "draft_sections").mkdir()
    (run_dir / "draft_sections" / "intro.md").write_text(
        "# 引言\n\nLLM 幻觉指模型生成与事实不符的内容。", encoding="utf-8"
    )

    resp = client.post(
        f"{BASE}/{run['run_id']}/run",
        json={"workspace_path": str(workspace), "stage": "assemble"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"] is True
    assert data["stage"] == "assemble"
    assert (run_dir / "draft.md").is_file()


def test_passport_manifest(client, workspace):
    run = _create(client, workspace)
    resp = client.post(
        f"{BASE}/{run['run_id']}/passport",
        json={"workspace_path": str(workspace), "make_zip": False},
    )
    assert resp.status_code == 200, resp.text
    manifest = resp.json()
    assert manifest["schema_version"] == "2"
    assert manifest["run_id"] == run["run_id"]
    assert manifest["paths"]["dir"]
    assert any(item["path"] == "README.md" for item in manifest["files"])


# ── PRISMA 系统综述筛选 ──────────────────────────────────────

_PRISMA_PAPERS = [
    {
        "paper_key": "p1",
        "title": "LLM Hallucination Survey",
        "authors": ["Alice Zhang"],
        "year": "2024",
        "abstract": "survey",
    },
    {
        "paper_key": "p2",
        "title": "Old Study",
        "authors": ["Bob Li"],
        "year": "2010",
        "abstract": "",
    },
    {
        "paper_key": "p3",
        "title": "Retracted LLM Study",
        "authors": ["Chen Wu"],
        "year": "2023",
        "abstract": "",
    },
]


def _seed_papers(workspace: Path, run_id: str, papers: list) -> None:
    run_dir = _run_dir(workspace, run_id)
    (run_dir / "papers.jsonl").write_text(
        "\n".join(json.dumps(p, ensure_ascii=False) for p in papers) + "\n",
        encoding="utf-8",
    )


def test_prisma_dual_endpoint_merges_and_persists(client, workspace):
    created = _create(client, workspace)
    run_id = created["run_id"]
    _seed_papers(workspace, run_id, _PRISMA_PAPERS)
    resp = client.post(
        f"{BASE}/{run_id}/prisma/dual",
        json={
            "workspace_path": str(workspace),
            "criteria": {
                "include_keywords": ["LLM"],
                "exclude_keywords": ["retracted"],
                "min_year": 2020,
            },
            "decisions_b": [
                {"paper_key": "p1", "decision": "include"},
                {"paper_key": "p2", "decision": "exclude"},
                {"paper_key": "p3", "decision": "exclude"},
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    report = resp.json()
    decisions = {item["paper_key"]: item["decision"] for item in report["items"]}
    assert decisions == {"p1": "include", "p2": "exclude", "p3": "exclude"}
    assert report["agreement"]["n"] == 3
    assert report["agreement"]["observed_agreement"] == 1.0
    assert (_run_dir(workspace, run_id) / "prisma_dual_screen.json").is_file()


def test_prisma_dual_requires_second_screen(client, workspace):
    created = _create(client, workspace)
    run_id = created["run_id"]
    _seed_papers(workspace, run_id, _PRISMA_PAPERS)
    resp = client.post(
        f"{BASE}/{run_id}/prisma/dual",
        json={
            "workspace_path": str(workspace),
            "criteria": {"include_keywords": ["LLM"]},
        },
    )
    assert resp.status_code == 400
    assert "decisions_b" in resp.json()["detail"]


def test_prisma_screen_persists_report_and_get_returns_it(client, workspace):
    created = _create(client, workspace)
    run_id = created["run_id"]
    _seed_papers(workspace, run_id, _PRISMA_PAPERS)

    resp = client.post(
        f"{BASE}/{run_id}/prisma/screen",
        json={
            "workspace_path": str(workspace),
            "criteria": {
                "include_keywords": ["LLM"],
                "exclude_keywords": ["retracted"],
                "min_year": 2020,
            },
        },
    )
    assert resp.status_code == 200, resp.text
    report = resp.json()
    decisions = {item["paper_key"]: item for item in report["items"]}
    assert decisions["p1"]["decision"] == "include"
    assert decisions["p2"]["decision"] == "exclude"
    assert decisions["p2"]["reason"] == "year_out_of_range"
    assert decisions["p3"]["reason"] == "excluded_keyword:retracted"
    assert report["flow"]["studies_included"] == 1
    assert (_run_dir(workspace, run_id) / "prisma_screening.json").is_file()

    got = client.get(f"{BASE}/{run_id}/prisma", params=_ws(workspace))
    assert got.status_code == 200, got.text
    assert got.json()["flow"] == report["flow"]


def test_prisma_get_before_screen_is_404(client, workspace):
    created = _create(client, workspace)
    resp = client.get(f"{BASE}/{created['run_id']}/prisma", params=_ws(workspace))
    assert resp.status_code == 404


def test_prisma_screen_empty_pool_returns_409(client, workspace):
    created = _create(client, workspace)
    resp = client.post(
        f"{BASE}/{created['run_id']}/prisma/screen",
        json={"workspace_path": str(workspace), "criteria": {}},
    )
    assert resp.status_code == 409


def test_prisma_decisions_override_accumulates_and_rejects_invalid(client, workspace):
    created = _create(client, workspace)
    run_id = created["run_id"]
    _seed_papers(workspace, run_id, _PRISMA_PAPERS)
    first = client.post(
        f"{BASE}/{run_id}/prisma/screen",
        json={
            "workspace_path": str(workspace),
            "criteria": {"include_keywords": ["LLM"], "min_year": 2020},
        },
    )
    assert first.status_code == 200, first.text

    resp = client.post(
        f"{BASE}/{run_id}/prisma/decisions",
        json={
            "workspace_path": str(workspace),
            "decisions": [
                {"paper_key": "p2", "decision": "include", "reason": "经典奠基工作"}
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    report = resp.json()
    decisions = {item["paper_key"]: item for item in report["items"]}
    assert decisions["p2"]["decision"] == "include"
    assert decisions["p2"]["reason"] == "经典奠基工作"
    assert report["flow"]["studies_included"] == 3
    assert report["criteria"]["min_year"] == 2020

    bad = client.post(
        f"{BASE}/{run_id}/prisma/decisions",
        json={
            "workspace_path": str(workspace),
            "decisions": [{"paper_key": "p1", "decision": "maybe"}],
        },
    )
    assert bad.status_code == 400


def test_prisma_decisions_before_screen_returns_409(client, workspace):
    created = _create(client, workspace)
    resp = client.post(
        f"{BASE}/{created['run_id']}/prisma/decisions",
        json={"workspace_path": str(workspace), "decisions": []},
    )
    assert resp.status_code == 409
