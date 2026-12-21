"""完整性人工裁定（override）子路由测试。

覆盖：
- 无 LLM → 全 SUSPECTED → pending 不静默通过 → 逐条 override_with_reason 后通过；
- override 校验（空理由 / 未知 action / FAIL 不可 override / 未知 report_id）；
- 检查自动登记 integrity_report 产物（审计摘要），override 后追加更新留档；
- 响应 verdict 统一大写（与前端 ModeVerdictValue 一致）。
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.research_pipeline.artifacts import MemoryArtifactStore
from backend.research_pipeline.router import (
    StateStore,
    create_research_pipeline_router,
)

BASE = "/api/v1/research-pipeline"


def _make_client(judge=None) -> TestClient:
    app = FastAPI()
    app.include_router(
        create_research_pipeline_router(
            store=StateStore(),
            artifact_store=MemoryArtifactStore(),
            llm_provider=(lambda: judge) if judge is not None else None,
        )
    )
    return TestClient(app)


def _init(client: TestClient, project_id: str = "p1") -> None:
    resp = client.post(f"{BASE}/init", json={"project_id": project_id})
    assert resp.status_code == 200, resp.text


async def _suspected_judge(prompt: str) -> str:
    return '{"verdict": "SUSPECTED", "reasoning": "可疑"}'


async def _fail_m2_judge(prompt: str) -> str:
    if "所有引用" in prompt:
        return '{"verdict": "FAIL", "reasoning": "引用有误"}'
    return '{"verdict": "PASS", "reasoning": "ok"}'


async def _insufficient_m1_judge(prompt: str) -> str:
    if "方法实现描述" in prompt:
        return '{"verdict": "INSUFFICIENT_EVIDENCE", "reasoning": "缺少运行日志"}'
    return '{"verdict": "PASS", "reasoning": "ok"}'


def test_override_flow_clears_pending_and_passes():
    client = _make_client(_suspected_judge)
    _init(client)
    resp = client.post(
        f"{BASE}/p1/integrity-check",
        json={"paper_content": "草稿正文", "stage": "pre_integrity"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["passed"] is False
    assert data["pending_count"] == 6  # M4 仅 flag
    assert data["failure_count"] == 0
    assert data["strict"] is False
    report_id = data["report_id"]
    assert report_id
    # verdict 统一大写
    assert {item["verdict"] for item in data["results"]} == {"SUSPECTED"}

    pending_modes = ["M1", "M2", "M3", "M5", "M6", "M7"]
    for mode in pending_modes:
        resp = client.post(
            f"{BASE}/p1/integrity-check/override",
            json={
                "report_id": report_id,
                "mode": mode,
                "action": "override_with_reason",
                "reason": f"已人工复核 {mode}",
            },
        )
        assert resp.status_code == 200, resp.text
    final = resp.json()
    assert final["passed"] is True
    assert final["pending_count"] == 0
    assert len(final["overrides"]) == 6
    assert {o["mode"] for o in final["overrides"]} == set(pending_modes)


def test_override_rejects_bad_requests():
    client = _make_client(_suspected_judge)
    _init(client)
    report = client.post(
        f"{BASE}/p1/integrity-check",
        json={"paper_content": "草稿正文", "stage": "pre_integrity"},
    ).json()
    report_id = report["report_id"]

    # 未知 report_id
    resp = client.post(
        f"{BASE}/p1/integrity-check/override",
        json={"report_id": "nope", "mode": "M1", "action": "fix"},
    )
    assert resp.status_code == 404

    # 清除型动作缺理由
    resp = client.post(
        f"{BASE}/p1/integrity-check/override",
        json={
            "report_id": report_id,
            "mode": "M1",
            "action": "override_with_reason",
            "reason": " ",
        },
    )
    assert resp.status_code == 400
    assert "理由" in resp.json()["detail"]

    # 未知动作
    resp = client.post(
        f"{BASE}/p1/integrity-check/override",
        json={"report_id": report_id, "mode": "M1", "action": "accept_all"},
    )
    assert resp.status_code == 400

    # accept_insufficient 不适用于 SUSPECTED
    resp = client.post(
        f"{BASE}/p1/integrity-check/override",
        json={
            "report_id": report_id,
            "mode": "M1",
            "action": "accept_insufficient",
            "reason": "接受",
        },
    )
    assert resp.status_code == 400


def test_fail_cannot_be_overridden():
    client = _make_client(_fail_m2_judge)
    _init(client)
    data = client.post(
        f"{BASE}/p1/integrity-check",
        json={"paper_content": "草稿正文", "stage": "pre_integrity"},
    ).json()
    assert data["passed"] is False
    assert data["failure_count"] == 1
    resp = client.post(
        f"{BASE}/p1/integrity-check/override",
        json={
            "report_id": data["report_id"],
            "mode": "M2",
            "action": "override_with_reason",
            "reason": "想强行通过",
        },
    )
    assert resp.status_code == 400
    assert "FAIL" in resp.json()["detail"]


def test_insufficient_evidence_can_accept_insufficient():
    client = _make_client(_insufficient_m1_judge)
    _init(client)
    data = client.post(
        f"{BASE}/p1/integrity-check",
        json={"paper_content": "草稿正文", "stage": "pre_integrity"},
    ).json()
    assert data["insufficient_count"] == 1
    assert [
        r["mode"]
        for r in data["results"]
        if r["verdict"] == "INSUFFICIENT_EVIDENCE"
    ] == ["M1"]
    assert data["passed"] is False
    resp = client.post(
        f"{BASE}/p1/integrity-check/override",
        json={
            "report_id": data["report_id"],
            "mode": "M1",
            "action": "accept_insufficient",
            "reason": "已线下核对",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["passed"] is True


def test_integrity_check_records_artifact_and_override_updates_it():
    client = _make_client(_suspected_judge)
    _init(client)
    data = client.post(
        f"{BASE}/p1/integrity-check",
        json={"paper_content": "草稿正文", "stage": "pre_integrity"},
    ).json()
    artifacts = client.get(f"{BASE}/p1/artifacts").json()["artifacts"]
    integrity_artifacts = [a for a in artifacts if a["kind"] == "integrity_report"]
    assert len(integrity_artifacts) == 1
    meta = integrity_artifacts[0]["metadata"]
    assert meta["report_id"] == data["report_id"]
    assert meta["stage"] == "pre_integrity"
    assert meta["passed"] is False
    assert set(meta["pending_modes"]) == {"M1", "M2", "M3", "M5", "M6", "M7"}

    client.post(
        f"{BASE}/p1/integrity-check/override",
        json={
            "report_id": data["report_id"],
            "mode": "M1",
            "action": "override_with_reason",
            "reason": "复核",
        },
    )
    artifacts = client.get(f"{BASE}/p1/artifacts").json()["artifacts"]
    integrity_artifacts = [a for a in artifacts if a["kind"] == "integrity_report"]
    assert len(integrity_artifacts) == 2  # 追加更新留档
    newest = max(integrity_artifacts, key=lambda a: a["created_at"])
    overrides = newest["metadata"]["overrides"]
    assert overrides
    assert overrides[0]["mode"] == "M1"
    assert overrides[0]["reason"] == "复核"


def test_post_integrity_check_is_strict():
    client = _make_client(_suspected_judge)
    _init(client)
    data = client.post(
        f"{BASE}/p1/integrity-check",
        json={"paper_content": "草稿正文", "stage": "post_integrity"},
    ).json()
    assert data["strict"] is True
    assert data["pending_count"] == 7  # 零容忍：M4 也阻塞
    assert data["passed"] is False


def test_unknown_stage_does_not_record_artifact():
    app = FastAPI()
    app.include_router(
        create_research_pipeline_router(
            store=StateStore(),
            artifact_store=MemoryArtifactStore(),
        )
    )
    client = TestClient(app)
    _init(client)
    client.post(
        f"{BASE}/p1/integrity-check",
        json={"paper_content": "草稿正文", "stage": ""},
    )
    artifacts = client.get(f"{BASE}/p1/artifacts").json()["artifacts"]
    assert [a for a in artifacts if a["kind"] == "integrity_report"] == []


def test_override_rejects_cross_project_report():
    client = _make_client(_suspected_judge)
    _init(client, "p1")
    _init(client, "p2")
    data = client.post(
        f"{BASE}/p1/integrity-check",
        json={"paper_content": "草稿正文", "stage": "pre_integrity"},
    ).json()
    resp = client.post(
        f"{BASE}/p2/integrity-check/override",
        json={
            "report_id": data["report_id"],
            "mode": "M1",
            "action": "override_with_reason",
            "reason": "跨项目改别人的报告",
        },
    )
    assert resp.status_code == 404
    # 原项目报告未被改动
    resp = client.post(
        f"{BASE}/p1/integrity-check/override",
        json={
            "report_id": data["report_id"],
            "mode": "M1",
            "action": "override_with_reason",
            "reason": "正常复核",
        },
    )
    assert resp.status_code == 200
    assert [o["mode"] for o in resp.json()["overrides"]] == ["M1"]


def test_fix_action_allowed_on_fail_but_does_not_clear():
    client = _make_client(_fail_m2_judge)
    _init(client)
    data = client.post(
        f"{BASE}/p1/integrity-check",
        json={"paper_content": "草稿正文", "stage": "pre_integrity"},
    ).json()
    resp = client.post(
        f"{BASE}/p1/integrity-check/override",
        json={
            "report_id": data["report_id"],
            "mode": "M2",
            "action": "fix",
            "reason": "",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["passed"] is False
    assert body["failure_count"] == 1
    assert body["overrides"][0]["action"] == "fix"


def test_override_reason_length_is_bounded():
    client = _make_client(_suspected_judge)
    _init(client)
    data = client.post(
        f"{BASE}/p1/integrity-check",
        json={"paper_content": "草稿正文", "stage": "pre_integrity"},
    ).json()
    resp = client.post(
        f"{BASE}/p1/integrity-check/override",
        json={
            "report_id": data["report_id"],
            "mode": "M1",
            "action": "override_with_reason",
            "reason": "x" * 5000,
        },
    )
    assert resp.status_code == 422
