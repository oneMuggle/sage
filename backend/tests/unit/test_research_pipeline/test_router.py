"""科研流水线 REST API 路由测试（显式 checkpoint 确认 + 持久化）。"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.data.database import Database
from backend.research_pipeline.router import create_research_pipeline_router
from backend.research_pipeline.store import PipelineStateRepository, SqliteStateStore


@pytest.fixture()
def db():
    with tempfile.TemporaryDirectory() as tmpdir:
        database = Database(str(Path(tmpdir) / "router.db"))
        database.init_db()
        try:
            yield database
        finally:
            database.close()


@pytest.fixture()
def store(db):
    repo = PipelineStateRepository(db)
    repo.ensure_schema()
    return SqliteStateStore(repo)


@pytest.fixture()
def client(store):
    app = FastAPI()
    app.include_router(create_research_pipeline_router(store=store))
    return TestClient(app)


def _init(client, project_id="p1", start_stage=None):
    body = {"project_id": project_id}
    if start_stage:
        body["start_stage"] = start_stage
    resp = client.post("/api/v1/research-pipeline/init", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _current_checkpoint(state):
    current = [cp for cp in state["checkpoints"] if cp["stage"] == state["current_stage"]]
    assert current
    return current[-1]


def _confirm(client, project_id, checkpoint_id, decision=None, note=None):
    body = {}
    if decision is not None:
        body["decision"] = decision
    if note is not None:
        body["note"] = note
    return client.post(
        f"/api/v1/research-pipeline/{project_id}/checkpoints/{checkpoint_id}/confirm",
        json=body,
    )


def _skip(client, project_id, checkpoint_id, reason):
    return client.post(
        f"/api/v1/research-pipeline/{project_id}/checkpoints/{checkpoint_id}/skip",
        json={"reason": reason},
    )


def _advance(client, project_id, **body):
    return client.post(f"/api/v1/research-pipeline/{project_id}/advance", json=body)


def test_get_unknown_project_returns_404(client):
    resp = client.get("/api/v1/research-pipeline/p-missing")
    assert resp.status_code == 404


def test_init_and_get_roundtrip(client):
    state = _init(client)
    assert state["current_stage"] == "ideation"
    assert state["status"] == "active"
    assert len(state["checkpoints"]) == 1
    assert state["checkpoints"][0]["status"] == "pending"
    assert state["checkpoints"][0]["note"] is None

    fetched = client.get("/api/v1/research-pipeline/p1").json()
    assert fetched == state


def test_init_is_idempotent(client):
    first = _init(client)
    cp_id = first["checkpoints"][0]["id"]
    _confirm(client, "p1", cp_id, note="确认")

    second = _init(client)
    assert second["created_at"] == first["created_at"]
    assert second["checkpoints"][0]["status"] == "confirmed"
    assert second["checkpoints"][0]["note"] == "确认"


def test_advance_without_decision_returns_409(client):
    _init(client)
    resp = _advance(client, "p1")
    assert resp.status_code == 409
    assert "尚未确认" in resp.json()["detail"]


def test_confirm_then_advance(client):
    state = _init(client)
    cp = _current_checkpoint(state)
    confirmed = _confirm(client, "p1", cp["id"], note="方向确认")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["checkpoints"][0]["status"] == "confirmed"
    assert confirmed.json()["checkpoints"][0]["note"] == "方向确认"

    advanced = _advance(client, "p1")
    assert advanced.status_code == 200, advanced.text
    data = advanced.json()
    assert data["current_stage"] == "literature"
    assert len(data["checkpoints"]) == 2
    assert data["checkpoints"][1]["status"] == "pending"


def test_confirm_unknown_checkpoint_returns_409(client):
    _init(client)
    resp = _confirm(client, "p1", "no-such-checkpoint")
    assert resp.status_code == 409


def test_skip_requires_reason(client):
    state = _init(client)
    cp = _current_checkpoint(state)
    resp = _skip(client, "p1", cp["id"], "   ")
    assert resp.status_code == 409

    missing_body = client.post(
        f"/api/v1/research-pipeline/p1/checkpoints/{cp['id']}/skip", json={}
    )
    assert missing_body.status_code == 422


def test_skip_mandatory_stage_rejected(client):
    state = _init(client, start_stage="review")
    cp = _current_checkpoint(state)
    resp = _skip(client, "p1", cp["id"], "想跳过审稿")
    assert resp.status_code == 409
    assert "强制确认" in resp.json()["detail"]


def test_skip_optional_then_advance(client):
    state = _init(client)
    cp = _current_checkpoint(state)
    skipped = _skip(client, "p1", cp["id"], "方向由导师指定")
    assert skipped.status_code == 200, skipped.text
    assert skipped.json()["checkpoints"][0]["status"] == "skipped"
    assert skipped.json()["checkpoints"][0]["note"] == "方向由导师指定"

    advanced = _advance(client, "p1")
    assert advanced.status_code == 200, advanced.text
    assert advanced.json()["current_stage"] == "literature"


def test_full_flow_with_integrity_and_review_decision(client):
    _init(client)

    for _ in range(4):
        state = client.get("/api/v1/research-pipeline/p1").json()
        cp = _current_checkpoint(state)
        assert _confirm(client, "p1", cp["id"]).status_code == 200
        assert _advance(client, "p1").status_code == 200

    # pre_integrity PASS → review
    state = client.get("/api/v1/research-pipeline/p1").json()
    assert state["current_stage"] == "pre_integrity"
    cp = _current_checkpoint(state)
    assert _confirm(client, "p1", cp["id"]).status_code == 200
    resp = _advance(client, "p1", integrity_passed=True)
    assert resp.status_code == 200, resp.text
    assert resp.json()["current_stage"] == "review"

    # REVIEW 强制确认：decision 记录在 checkpoint 上，advance 无需再传
    state = resp.json()
    cp = _current_checkpoint(state)
    assert _confirm(client, "p1", cp["id"], decision="minor").status_code == 200
    resp = _advance(client, "p1")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["current_stage"] == "revision"
    assert data["revision_round"] == 1
    review_cp = [
        c for c in data["checkpoints"] if c["stage"] == "review" and c["status"] == "confirmed"
    ]
    assert review_cp
    assert review_cp[-1]["user_decision"] == "minor"

    # REVISION 无需显式 target_stage：默认推进到终检（原先 400 断点）
    cp = _current_checkpoint(data)
    assert _confirm(client, "p1", cp["id"]).status_code == 200
    resp = _advance(client, "p1")
    assert resp.status_code == 200, resp.text
    assert resp.json()["current_stage"] == "post_integrity"


def test_revision_explicit_review_target(client):
    _init(client, start_stage="revision")
    state = client.get("/api/v1/research-pipeline/p1").json()
    cp = _current_checkpoint(state)
    assert _confirm(client, "p1", cp["id"]).status_code == 200
    resp = _advance(client, "p1", target_stage="review")
    assert resp.status_code == 200, resp.text
    assert resp.json()["current_stage"] == "review"


def test_integrity_fail_returns_to_writing(client):
    _init(client)
    for _ in range(4):
        state = client.get("/api/v1/research-pipeline/p1").json()
        cp = _current_checkpoint(state)
        assert _confirm(client, "p1", cp["id"]).status_code == 200
        assert _advance(client, "p1").status_code == 200
    state = client.get("/api/v1/research-pipeline/p1").json()
    assert state["current_stage"] == "pre_integrity"
    cp = _current_checkpoint(state)
    assert _confirm(client, "p1", cp["id"]).status_code == 200
    resp = _advance(client, "p1", integrity_passed=False)
    assert resp.status_code == 200, resp.text
    assert resp.json()["current_stage"] == "writing"


def test_state_persists_across_router_instances(db):
    repo1 = PipelineStateRepository(db)
    repo1.ensure_schema()
    app1 = FastAPI()
    app1.include_router(create_research_pipeline_router(store=SqliteStateStore(repo1)))
    client1 = TestClient(app1)

    state = _init(client1, "p-persist")
    cp = _current_checkpoint(state)
    assert _confirm(client1, "p-persist", cp["id"], note="持久化验证").status_code == 200

    repo2 = PipelineStateRepository(db)
    repo2.ensure_schema()
    app2 = FastAPI()
    app2.include_router(create_research_pipeline_router(store=SqliteStateStore(repo2)))
    client2 = TestClient(app2)

    loaded = client2.get("/api/v1/research-pipeline/p-persist").json()
    assert loaded["checkpoints"][0]["status"] == "confirmed"
    assert loaded["checkpoints"][0]["note"] == "持久化验证"


def test_reopen_returns_to_earlier_stage(client):
    state = _init(client)
    cp = _current_checkpoint(state)
    assert _confirm(client, "p1", cp["id"]).status_code == 200
    resp = _advance(client, "p1", target_stage="literature")
    assert resp.status_code == 200, resp.text
    cp2 = _current_checkpoint(resp.json())
    assert _confirm(client, "p1", cp2["id"]).status_code == 200
    assert _advance(client, "p1", target_stage="planning").status_code == 200

    resp = client.post(
        "/api/v1/research-pipeline/p1/reopen",
        json={"target_stage": "literature", "reason": "补充文献"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["current_stage"] == "literature"
    assert data["status"] == "active"
    latest = _current_checkpoint(data)
    assert latest["status"] == "pending"
    assert latest["note"] == "补充文献"


def test_reopen_forward_jump_rejected(client):
    _init(client)
    resp = client.post(
        "/api/v1/research-pipeline/p1/reopen",
        json={"target_stage": "review"},
    )
    assert resp.status_code == 409
    assert "不能向前跳转" in resp.json()["detail"]


def test_reopen_invalid_stage_and_uninitialized(client):
    _init(client)
    resp = client.post(
        "/api/v1/research-pipeline/p1/reopen",
        json={"target_stage": "nope"},
    )
    assert resp.status_code == 400
    resp = client.post(
        "/api/v1/research-pipeline/missing/reopen",
        json={"target_stage": "ideation"},
    )
    assert resp.status_code == 404


def test_reset_replaces_state_and_accepts_start_stage(client):
    state = _init(client)
    cp = _current_checkpoint(state)
    assert _confirm(client, "p1", cp["id"]).status_code == 200
    assert _advance(client, "p1", target_stage="literature").status_code == 200

    resp = client.post(
        "/api/v1/research-pipeline/p1/reset", json={"start_stage": "review"}
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["current_stage"] == "review"
    assert data["status"] == "active"
    assert len(data["checkpoints"]) == 1
    assert data["checkpoints"][0]["status"] == "pending"

    resp = client.post("/api/v1/research-pipeline/p1/reset", json={})
    assert resp.status_code == 200, resp.text
    assert resp.json()["current_stage"] == "ideation"

    resp = client.post(
        "/api/v1/research-pipeline/p1/reset", json={"start_stage": "nope"}
    )
    assert resp.status_code == 400
    resp = client.post("/api/v1/research-pipeline/missing/reset", json={})
    assert resp.status_code == 404


def test_init_with_max_revision_rounds_and_bad_values(client):
    resp = client.post(
        "/api/v1/research-pipeline/init",
        json={"project_id": "p1", "max_revision_rounds": 3},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["max_revision_rounds"] == 3
    for bad in (0, 6):
        resp_bad = client.post(
            "/api/v1/research-pipeline/init",
            json={"project_id": f"p-bad-{bad}", "max_revision_rounds": bad},
        )
        assert resp_bad.status_code == 400


def test_init_default_max_revision_rounds(client):
    data = _init(client)
    assert data["max_revision_rounds"] == 2


def test_reset_accepts_max_revision_rounds(client):
    _init(client)
    resp = client.post(
        "/api/v1/research-pipeline/p1/reset",
        json={"start_stage": "writing", "max_revision_rounds": 4},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["current_stage"] == "writing"
    assert body["max_revision_rounds"] == 4


def test_jump_endpoint_clamps_and_skips(client):
    _init(client)
    resp = client.post(
        "/api/v1/research-pipeline/p1/jump",
        json={"target_stage": "revision", "reason": "已有初稿"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["current_stage"] == "pre_integrity"
    by_stage = {}
    for cp in body["checkpoints"]:
        by_stage.setdefault(cp["stage"], cp)
    assert by_stage["literature"]["status"] == "skipped"
    assert by_stage["literature"]["note"] == "已有初稿"
    assert by_stage["pre_integrity"]["status"] == "pending"


def test_jump_invalid_stage_400_and_uninitialized_404(client):
    assert (
        client.post(
            "/api/v1/research-pipeline/p1/jump", json={"target_stage": "nope"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/research-pipeline/p1/jump", json={"target_stage": "writing"}
        ).status_code
        == 404
    )


def test_jump_backward_409(client):
    _init(client, start_stage="planning")
    resp = client.post(
        "/api/v1/research-pipeline/p1/jump", json={"target_stage": "ideation"}
    )
    assert resp.status_code == 409


def test_jump_mandatory_pending_409(client):
    _init(client, start_stage="pre_integrity")
    resp = client.post(
        "/api/v1/research-pipeline/p1/jump", json={"target_stage": "finalize"}
    )
    assert resp.status_code == 409


def test_complete_endpoint_marks_completed_and_idempotent(client):
    assert (
        client.post("/api/v1/research-pipeline/p-missing/complete").status_code == 404
    )
    _init(client)
    first = client.post("/api/v1/research-pipeline/p1/complete")
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "completed"
    again = client.post("/api/v1/research-pipeline/p1/complete")
    assert again.status_code == 200
    assert again.json()["status"] == "completed"
    revived = client.post(
        "/api/v1/research-pipeline/p1/reopen", json={"target_stage": "ideation"}
    )
    assert revived.status_code == 200
    assert revived.json()["status"] == "active"


def _flex_client(store, *, outline_items=None, writing_statuses=None):
    from backend.research_pipeline.outline_store import MemoryPlanningOutlineStore

    outline_store = MemoryPlanningOutlineStore()
    if outline_items:
        outline_store.save("p1", outline_items)
    app = FastAPI()
    app.include_router(
        create_research_pipeline_router(
            store=store,
            outline_store=outline_store,
            writing_statuses_lister=lambda _pid: list(writing_statuses or []),
        )
    )
    return TestClient(app)


def test_entry_suggestion_uninitialized_returns_ideation(store):
    client = _flex_client(store)
    resp = client.get("/api/v1/research-pipeline/p-uninit/entry-suggestion")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["initialized"] is False
    assert body["recommended_stage"] == "ideation"


def test_entry_suggestion_lists_rq_brief_material(store):
    client = _flex_client(store)
    _init(client, "p1")
    recorded = client.post(
        "/api/v1/research-pipeline/p1/artifacts",
        json={"stage": "ideation", "kind": "rq_brief", "metadata": {}},
    )
    assert recorded.status_code == 200, recorded.text
    resp = client.get("/api/v1/research-pipeline/p1/entry-suggestion")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["initialized"] is True
    assert body["recommended_stage"] == "ideation"
    assert any(m["kind"] == "rq_brief" for m in body["materials"])


def test_entry_suggestion_outline_with_gap(store):
    outline_items = [{"id": "i1", "title": "引言", "level": 1}]
    client = _flex_client(store, outline_items=outline_items)
    resp = client.get("/api/v1/research-pipeline/p1/entry-suggestion")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["initialized"] is False
    assert body["recommended_stage"] == "writing"
    codes = [g["code"] for g in body["gaps"]]
    assert "missing_literature_pool" in codes


def test_entry_suggestion_assembled_draft_via_writing_lister(store):
    client = _flex_client(store, writing_statuses=["assembled"])
    resp = client.get("/api/v1/research-pipeline/p1/entry-suggestion")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["recommended_stage"] == "pre_integrity"
    assert any(m["kind"] == "draft" for m in body["materials"])


def test_reset_preserves_max_revision_rounds_when_omitted(client):
    created = client.post(
        "/api/v1/research-pipeline/init",
        json={"project_id": "p1", "max_revision_rounds": 4},
    )
    assert created.status_code == 200, created.text
    resp = client.post("/api/v1/research-pipeline/p1/reset", json={})
    assert resp.status_code == 200, resp.text
    assert resp.json()["max_revision_rounds"] == 4


def test_auto_advance_endpoint_toggles_and_trust_advance(client):
    assert (
        client.post(
            "/api/v1/research-pipeline/p-missing/auto-advance",
            json={"enabled": True},
        ).status_code
        == 404
    )
    _init(client)
    resp = client.post(
        "/api/v1/research-pipeline/p1/auto-advance", json={"enabled": True}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["auto_advance"] is True

    advanced = _advance(client, "p1")
    assert advanced.status_code == 200, advanced.text
    data = advanced.json()
    assert data["current_stage"] == "literature"
    assert data["auto_advance_streak"] == 1
    ideation_cp = [c for c in data["checkpoints"] if c["stage"] == "ideation"][-1]
    assert ideation_cp["status"] == "confirmed"
    assert ideation_cp["user_decision"] == "auto"


def test_reset_preserves_auto_advance_flag(client):
    _init(client)
    client.post("/api/v1/research-pipeline/p1/auto-advance", json={"enabled": True})
    _advance(client, "p1")
    resp = client.post("/api/v1/research-pipeline/p1/reset", json={})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["auto_advance"] is True
    assert body["auto_advance_streak"] == 0
