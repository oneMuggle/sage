"""R&R 追溯矩阵（rr_matrix.py + /rr-matrix 端点）测试。"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.revision_coach.models import (
    CoachStatus,
    RevisionPatch,
    RevisionRound,
    RevisionSession,
)
from backend.revision_coach.router import create_revision_coach_router
from backend.revision_coach.rr_matrix import build_rr_matrix

BASE = "/api/v1/revision-coach"


def _ts() -> datetime:
    return datetime(2026, 12, 16, tzinfo=timezone.utc)  # noqa: UP017 — py38 兼容


def _session(roadmap, patches=(), rounds=()) -> RevisionSession:
    return RevisionSession(
        id="s-1",
        project_id="p1",
        paper_title="T",
        status=CoachStatus.ACTIVE,
        current_round=1,
        roadmap=tuple(roadmap),
        rounds=tuple(rounds),
        patches=tuple(patches),
    )


def _patch(pid, item, old, new, round_number=1, applied=False) -> RevisionPatch:
    return RevisionPatch(
        id=pid,
        round_number=round_number,
        roadmap_item=item,
        old_text=old,
        new_text=new,
        applied_at=_ts() if applied else None,
    )


def test_build_matrix_statuses_and_verification():
    rounds = (
        RevisionRound(
            round_number=1,
            started_at=_ts(),
            ended_at=_ts(),
            addressed_titles=("补充引用",),
        ),
    )
    patches = (
        _patch("a", "补充对照组", "旧对照", "新对照", applied=True),
        _patch("b", "重写讨论", "旧讨论", "新讨论"),
    )
    matrix = build_rr_matrix(
        _session(["补充对照组", "重写讨论", "补充引用", "精简摘要"], patches, rounds),
        draft="正文 新对照 内容",
    )
    assert [item.status for item in matrix.items] == [
        "applied",
        "patch_pending",
        "addressed",
        "open",
    ]
    assert [item.priority for item in matrix.items] == [1, 2, 3, 4]
    first = matrix.items[0]
    assert first.patches_total == 1
    assert first.patches_applied == 1
    assert first.rounds == (1,)
    assert first.verified is True
    assert matrix.items[1].verified is None
    assert matrix.items[2].rounds == (1,)
    assert matrix.summary == {
        "total": 4,
        "applied": 1,
        "patch_pending": 1,
        "addressed": 1,
        "open": 1,
        "verified": 1,
        "verification_failed": 0,
    }
    assert matrix.findings_check is None


def test_build_matrix_verification_fails_when_new_text_gone():
    patches = (_patch("a", "补充对照组", "旧对照", "新对照", applied=True),)
    matrix = build_rr_matrix(
        _session(["补充对照组"], patches), draft="正文只有别的内容"
    )
    item = matrix.items[0]
    assert item.status == "applied"
    assert item.verified is False
    assert "复验未过" in item.detail
    assert matrix.summary["verification_failed"] == 1
    assert matrix.summary["verified"] == 0


def test_build_matrix_applied_without_draft_is_unverifiable():
    patches = (_patch("a", "补充对照组", "旧对照", "新对照", applied=True),)
    matrix = build_rr_matrix(_session(["补充对照组"], patches))
    assert matrix.items[0].status == "applied"
    assert matrix.items[0].verified is None
    assert matrix.summary["verified"] == 0
    assert matrix.summary["verification_failed"] == 0


def test_build_matrix_findings_check():
    findings = [
        {"evidence": "证据一", "evidence_ok": True},
        {"evidence": "已不存在的片段", "evidence_ok": True},
        {"evidence": "", "evidence_ok": True},
        {"evidence": "任意片段", "evidence_ok": False},
    ]
    matrix = build_rr_matrix(
        _session([]), draft="正文含有 证据一 片段", findings=findings
    )
    assert matrix.findings_check == {
        "checked": 2,
        "resolved": 1,
        "still_present": 1,
        "unverifiable": 2,
    }
    assert matrix.items == ()
    assert matrix.summary["total"] == 0


def test_build_matrix_findings_with_empty_draft_are_unverifiable():
    findings = [{"evidence": "证据一", "evidence_ok": True}]
    matrix = build_rr_matrix(_session([]), draft="", findings=findings)
    assert matrix.findings_check == {
        "checked": 0,
        "resolved": 0,
        "still_present": 0,
        "unverifiable": 1,
    }


def test_build_matrix_deletion_patch_verification():
    patches = (_patch("d", "精简摘要", "冗长段落", "", applied=True),)
    gone = build_rr_matrix(_session(["精简摘要"], patches), draft="正文仅剩精简内容")
    assert gone.items[0].status == "applied"
    assert gone.items[0].verified is True

    still = build_rr_matrix(
        _session(["精简摘要"], patches), draft="正文 冗长段落 仍在"
    )
    assert still.items[0].verified is False
    assert still.summary["verification_failed"] == 1


def test_build_matrix_empty_roadmap():
    matrix = build_rr_matrix(_session([]))
    assert matrix.items == ()
    assert matrix.summary["total"] == 0
    assert matrix.findings_check is None


def _client() -> TestClient:
    async def llm(prompt: str) -> str:
        return ""

    app = FastAPI()
    app.include_router(create_revision_coach_router(llm_provider=lambda: llm))
    return TestClient(app)


def test_rr_matrix_endpoint_end_to_end():
    client = _client()
    started = client.post(
        f"{BASE}/start",
        json={"project_id": "p1", "roadmap": ["补充对照实验"]},
    ).json()
    session_id = started["id"]
    draft = "实验只覆盖了单一模型，缺少对照。"

    before = client.post(f"{BASE}/{session_id}/rr-matrix", json={"draft": draft})
    assert before.status_code == 200, before.text
    assert before.json()["items"][0]["status"] == "open"

    proposed = client.post(
        f"{BASE}/patches",
        json={
            "session_id": session_id,
            "old_text": "实验只覆盖了单一模型",
            "new_text": "实验覆盖了三个主流模型与对照基线",
            "roadmap_item": "补充对照实验",
        },
    )
    assert proposed.status_code == 200, proposed.text
    patch_id = proposed.json()["patches"][0]["id"]

    pending = client.post(
        f"{BASE}/{session_id}/rr-matrix", json={"draft": draft}
    ).json()
    assert pending["items"][0]["status"] == "patch_pending"

    applied = client.post(
        f"{BASE}/patches/{patch_id}/apply",
        json={"session_id": session_id, "draft": draft},
    )
    assert applied.status_code == 200, applied.text
    new_draft = applied.json()["draft"]

    after = client.post(
        f"{BASE}/{session_id}/rr-matrix",
        json={
            "draft": new_draft,
            "findings": [
                {
                    "role": "methodology_reviewer",
                    "severity": "major",
                    "title": "缺少对照",
                    "evidence": "实验只覆盖了单一模型",
                    "evidence_ok": True,
                }
            ],
        },
    ).json()
    item = after["items"][0]
    assert item["status"] == "applied"
    assert item["verified"] is True
    assert after["summary"]["verified"] == 1
    assert after["findings_check"] == {
        "checked": 1,
        "resolved": 1,
        "still_present": 0,
        "unverifiable": 0,
    }


def test_rr_matrix_unknown_session_404():
    client = _client()
    resp = client.post(f"{BASE}/missing/rr-matrix", json={"draft": "x"})
    assert resp.status_code == 404
