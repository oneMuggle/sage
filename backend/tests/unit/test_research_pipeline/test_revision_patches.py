"""修订补丁（P1-3）单元测试：提议 / 确定性应用 / diff 化 delta / REST。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.revision_coach.coach import (
    CoachError,
    complete_round,
    start_session,
)
from backend.revision_coach.models import RevisionPatch
from backend.revision_coach.patches import (
    apply_patch,
    deterministic_delta,
    propose_patch,
)
from backend.revision_coach.router import create_revision_coach_router

DRAFT = "我们在三个数据集上做了实验。实验只覆盖了单一模型，缺少对照。"


async def _session(roadmap=None):
    return await start_session(
        project_id="p1",
        roadmap=roadmap if roadmap is not None else ["补充对照实验"],
        llm_call=None,
    )


# ── propose ─────────────────────────────────────────────────────────────────


async def test_propose_patch_adds_unapplied_patch():
    session = await _session()
    updated = propose_patch(
        session,
        old_text="实验只覆盖了单一模型",
        new_text="实验覆盖了三个主流模型",
        roadmap_item="补充对照实验",
        rationale="回应审稿人的泛化性质疑",
    )
    assert len(updated.patches) == 1
    patch = updated.patches[0]
    assert patch.round_number == 1
    assert patch.is_applied is False
    assert patch.roadmap_item == "补充对照实验"
    data = updated.to_dict()
    assert data["patches"][0]["applied"] is False


async def test_propose_patch_rejects_empty_old_text():
    session = await _session()
    with pytest.raises(CoachError):
        propose_patch(session, old_text="  ", new_text="x")


async def test_propose_patch_rejects_identical_text():
    session = await _session()
    with pytest.raises(CoachError):
        propose_patch(session, old_text="缺少对照", new_text="缺少对照")


async def test_propose_patch_rejects_unknown_roadmap_item():
    session = await _session()
    with pytest.raises(CoachError):
        propose_patch(session, old_text="缺少对照", new_text="已补充对照", roadmap_item="不存在项")


async def test_propose_patch_rejects_non_active_session():
    session = await _session()
    closed = await complete_round(session, llm_call=None)
    with pytest.raises(CoachError):
        propose_patch(closed, old_text="缺少对照", new_text="已补充对照")


# ── apply ───────────────────────────────────────────────────────────────────


async def test_apply_patch_replaces_text_and_marks_applied():
    session = await _session()
    session = propose_patch(
        session, old_text="实验只覆盖了单一模型", new_text="实验覆盖了三个主流模型"
    )
    patch_id = session.patches[0].id
    updated, new_draft = apply_patch(session, patch_id, DRAFT)
    assert "实验覆盖了三个主流模型" in new_draft
    assert "实验只覆盖了单一模型" not in new_draft
    assert updated.patches[0].is_applied is True


async def test_apply_patch_tolerates_whitespace_differences():
    session = await _session()
    session = propose_patch(
        session, old_text="实验只覆盖了单一模型，缺少对照", new_text="实验覆盖三个模型并有对照"
    )
    draft = "我们在三个数据集上做了实验。实验只覆盖了\n单一模型，  缺少对照。"
    updated, new_draft = apply_patch(session, session.patches[0].id, draft)
    assert "实验覆盖三个模型并有对照" in new_draft


async def test_apply_patch_missing_text_raises():
    session = await _session()
    session = propose_patch(session, old_text="不存在的句子", new_text="替换")
    with pytest.raises(CoachError):
        apply_patch(session, session.patches[0].id, DRAFT)


async def test_apply_patch_ambiguous_text_raises():
    session = await _session()
    session = propose_patch(session, old_text="实验", new_text="试实验")
    with pytest.raises(CoachError):
        apply_patch(session, session.patches[0].id, DRAFT)


async def test_apply_patch_twice_raises():
    session = await _session()
    session = propose_patch(session, old_text="缺少对照", new_text="补充了对照")
    updated, _ = apply_patch(session, session.patches[0].id, DRAFT)
    with pytest.raises(CoachError):
        apply_patch(updated, updated.patches[0].id, "缺少对照")


async def test_apply_unknown_patch_raises():
    session = await _session()
    with pytest.raises(CoachError):
        apply_patch(session, "ghost", DRAFT)


# ── diff 化 delta ───────────────────────────────────────────────────────────


def test_deterministic_delta_lists_applied_patches():
    patches = (
        RevisionPatch(
            id="a",
            round_number=1,
            roadmap_item="补充对照实验",
            old_text="缺对照",
            new_text="补了对照",
            applied_at=datetime.now(timezone.utc),  # noqa: UP017
        ),
        RevisionPatch(
            id="b",
            round_number=1,
            old_text="未应用",
            new_text="不生效",
        ),
    )
    delta = deterministic_delta(patches)
    assert delta.startswith("第 1 轮应用 1 处修改：")
    assert "补充对照实验" in delta
    assert "未应用" not in delta


async def test_complete_round_uses_deterministic_delta_with_patches():
    session = await _session(roadmap=["补充对照实验", "澄清实验设置"])
    session = propose_patch(
        session,
        old_text="实验只覆盖了单一模型",
        new_text="实验覆盖了三个主流模型",
        roadmap_item="补充对照实验",
    )
    updated, _ = apply_patch(session, session.patches[0].id, DRAFT)
    closed = await complete_round(updated, llm_call=None)
    round_ = closed.rounds[-1]
    assert "第 1 轮应用 1 处修改" in round_.delta_summary
    assert "补充对照实验" in round_.addressed_titles


async def test_complete_round_without_patches_keeps_legacy_delta():
    session = await _session()
    closed = await complete_round(session, llm_call=None)
    assert closed.rounds[-1].delta_summary == "本轮未产生实质改动。"


# ── REST ────────────────────────────────────────────────────────────────────


def _client() -> TestClient:
    async def llm(prompt: str) -> str:
        return ""

    app = FastAPI()
    app.include_router(create_revision_coach_router(llm_provider=lambda: llm))
    return TestClient(app)


BASE = "/api/v1/revision-coach"


def test_rest_propose_and_apply_patch():
    client = _client()
    started = client.post(
        f"{BASE}/start", json={"project_id": "p1", "roadmap": ["补充对照实验"]}
    ).json()
    session_id = started["id"]

    proposed = client.post(
        f"{BASE}/patches",
        json={
            "session_id": session_id,
            "old_text": "实验只覆盖了单一模型",
            "new_text": "实验覆盖了三个主流模型",
            "roadmap_item": "补充对照实验",
        },
    )
    assert proposed.status_code == 200, proposed.text
    body = proposed.json()
    assert len(body["patches"]) == 1
    patch_id = body["patches"][0]["id"]

    applied = client.post(
        f"{BASE}/patches/{patch_id}/apply",
        json={"session_id": session_id, "draft": DRAFT},
    )
    assert applied.status_code == 200, applied.text
    data = applied.json()
    assert "实验覆盖了三个主流模型" in data["draft"]
    assert data["session"]["patches"][0]["applied"] is True

    again = client.post(
        f"{BASE}/patches/{patch_id}/apply",
        json={"session_id": session_id, "draft": DRAFT},
    )
    assert again.status_code == 409


def test_rest_propose_patch_conflict():
    client = _client()
    started = client.post(f"{BASE}/start", json={"project_id": "p1"}).json()
    resp = client.post(
        f"{BASE}/patches",
        json={
            "session_id": started["id"],
            "old_text": "",
            "new_text": "x",
        },
    )
    assert resp.status_code == 409


def test_rest_session_exposes_max_rounds():
    from backend.research_pipeline.pipeline_state_machine import MAX_REVISION_ROUNDS

    client = _client()
    started = client.post(f"{BASE}/start", json={"project_id": "p1"})
    assert started.status_code == 200, started.text
    assert started.json()["max_rounds"] == MAX_REVISION_ROUNDS


def test_rest_start_accepts_max_rounds():
    client = _client()
    started = client.post(f"{BASE}/start", json={"project_id": "p1", "max_rounds": 3})
    assert started.status_code == 200, started.text
    assert started.json()["max_rounds"] == 3
    bad = client.post(f"{BASE}/start", json={"project_id": "p1", "max_rounds": 0})
    assert bad.status_code == 422
    too_many = client.post(f"{BASE}/start", json={"project_id": "p1", "max_rounds": 6})
    assert too_many.status_code == 422


def test_rest_start_default_max_rounds():
    from backend.research_pipeline.pipeline_state_machine import MAX_REVISION_ROUNDS

    client = _client()
    started = client.post(f"{BASE}/start", json={"project_id": "p1"})
    assert started.status_code == 200, started.text
    assert started.json()["max_rounds"] == MAX_REVISION_ROUNDS
