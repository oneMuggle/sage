"""v56 目标生命周期 P0 —— REST 集成测试（提案/验收闭环 + 校验加固）。

从 test_goal_lifecycle_p0.py 拆出（守 800 行棘轮）。
"""
# ruff: noqa: DTZ001, DTZ003 — 测试夹具使用合成时间，不依赖主机时区。

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from backend.domain.autonomous_goals import GoalStatus


@pytest.fixture()
async def api_client():
    from backend.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.mark.integration()
class TestGoalRouterV56:
    @pytest.mark.asyncio()
    async def test_create_with_contract_checkpoints_acceptance(self, api_client):
        resp = await api_client.post(
            "/api/v1/goals",
            json={
                "name": "v56 Create",
                "description": "带契约与检查点",
                "contract": {"outcome": "完成 X", "verification": "pytest"},
                "checkpoints": [
                    {"type": "file", "description": "README 存在", "file_path": "README.md"}
                ],
                "require_acceptance": True,
            },
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["contract"]["outcome"] == "完成 X"
        assert data["checkpoints"][0]["description"] == "README 存在"
        assert data["require_acceptance"] is True
        assert data["approved_digest"]
        # 默认时区与 domain 对齐为 local
        assert data["time_window"]["timezone"] == "local"

    @pytest.mark.asyncio()
    async def test_invalid_condition_type_is_422(self, api_client):
        resp = await api_client.post(
            "/api/v1/goals",
            json={
                "name": "bad", "description": "bad",
                "trigger_mode": "conditional",
                "execution_conditions": [{"type": "bogus", "params": {}}],
            },
        )
        assert resp.status_code == 422

    @pytest.mark.asyncio()
    async def test_invalid_condition_params_is_422(self, api_client):
        resp = await api_client.post(
            "/api/v1/goals",
            json={
                "name": "bad", "description": "bad",
                "trigger_mode": "conditional",
                "execution_conditions": [
                    {"type": "idle", "params": {"min_idle_minutes": "abc"}}
                ],
            },
        )
        assert resp.status_code == 422
        resp2 = await api_client.post(
            "/api/v1/goals",
            json={
                "name": "bad2", "description": "bad2",
                "trigger_mode": "conditional",
                "execution_conditions": [
                    {"type": "time_window", "params": {"start": "25:99"}}
                ],
            },
        )
        assert resp2.status_code == 422

    @pytest.mark.asyncio()
    async def test_invalid_time_window_and_timezone_is_422(self, api_client):
        resp = await api_client.post(
            "/api/v1/goals",
            json={"name": "t", "description": "t",
                  "time_window": {"off_peak_start": "99:99"}},
        )
        assert resp.status_code == 422
        resp2 = await api_client.post(
            "/api/v1/goals",
            json={"name": "t2", "description": "t2",
                  "time_window": {"timezone": "Not/AZone"}},
        )
        assert resp2.status_code == 422

    @pytest.mark.asyncio()
    async def test_put_status_direct_write_rejected(self, api_client):
        create = await api_client.post(
            "/api/v1/goals", json={"name": "put", "description": "put"}
        )
        goal_id = create.json()["id"]
        resp = await api_client.put(
            f"/api/v1/goals/{goal_id}", json={"status": "running"}
        )
        assert resp.status_code == 422

    @pytest.mark.asyncio()
    async def test_generate_checkpoints_requires_overwrite_when_existing(self, api_client):
        create = await api_client.post(
            "/api/v1/goals",
            json={
                "name": "cp guard", "description": "cp guard",
                "checkpoints": [
                    {"type": "file", "description": "f", "file_path": "a.md"}
                ],
            },
        )
        goal_id = create.json()["id"]
        resp = await api_client.post(f"/api/v1/goals/{goal_id}/generate-checkpoints")
        assert resp.status_code == 409

    @pytest.mark.asyncio()
    async def test_report_includes_rounds_field(self, api_client):
        create = await api_client.post(
            "/api/v1/goals", json={"name": "rpt", "description": "rpt"}
        )
        goal_id = create.json()["id"]
        resp = await api_client.get(f"/api/v1/goals/{goal_id}/report")
        assert resp.status_code == 200
        assert resp.json()["rounds"] == []

    @pytest.mark.asyncio()
    async def test_list_total_is_real_count(self, api_client):
        for i in range(2):
            await api_client.post(
                "/api/v1/goals", json={"name": f"pg{i}", "description": "p"}
            )
        resp = await api_client.get("/api/v1/goals?limit=1")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["items"]) == 1
        assert data["total"] >= 2

    @pytest.mark.asyncio()
    async def test_accept_and_reject_endpoints(self, api_client):
        from backend.data.goal_repository import GoalRepository

        create = await api_client.post(
            "/api/v1/goals",
            json={"name": "acc", "description": "acc", "require_acceptance": True},
        )
        goal_id = create.json()["id"]
        repo = GoalRepository()
        goal = repo.get(goal_id)
        goal.status = GoalStatus.AWAITING_ACCEPTANCE
        goal.delivery_summary = "## 交付摘要"
        repo.update(goal)

        reject = await api_client.post(
            f"/api/v1/goals/{goal_id}/reject", json={"feedback": "请补测试"}
        )
        assert reject.status_code == 200, reject.text
        assert reject.json()["status"] == "pending"
        assert reject.json()["acceptance_feedback"] == "请补测试"

        # 驳回后再造一次待验收 → 通过
        goal = repo.get(goal_id)
        goal.status = GoalStatus.AWAITING_ACCEPTANCE
        repo.update(goal)
        accept = await api_client.post(f"/api/v1/goals/{goal_id}/accept")
        assert accept.status_code == 200, accept.text
        assert accept.json()["status"] == "completed"

    @pytest.mark.asyncio()
    async def test_proposal_confirm_dismiss_flow(self, api_client):
        from backend.services.goal_proposal_service import (
            build_proposal_payload,
            store_proposal,
        )

        payload = build_proposal_payload(
            {
                "name": "提案目标",
                "description": "来自对话的提案",
                "contract": {"outcome": "完成报告"},
                "checkpoints": [
                    {"type": "file", "description": "报告文件", "file_path": "out/r.md"}
                ],
                "require_acceptance": True,
                "plan": [{"task_id": "t1", "description": "写报告"}],
            }
        )
        row = store_proposal("sess-x", payload)
        pid = row["id"]

        got = await api_client.get(f"/api/v1/goals/proposals/{pid}")
        assert got.status_code == 200
        assert got.json()["payload"]["name"] == "提案目标"

        # 确认 → 创建 Goal（幂等）
        confirm = await api_client.post(f"/api/v1/goals/proposals/{pid}/confirm")
        assert confirm.status_code == 200, confirm.text
        goal = confirm.json()["goal"]
        assert goal["name"] == "提案目标"
        assert goal["status"] == "pending"
        assert goal["session_id"] == "sess-x"
        assert goal["require_acceptance"] is True
        assert goal["checkpoints"][0]["description"] == "报告文件"
        confirm2 = await api_client.post(f"/api/v1/goals/proposals/{pid}/confirm")
        assert confirm2.status_code == 200
        assert confirm2.json()["goal"]["id"] == goal["id"]

        # 另一提案：忽略后不可确认
        row2 = store_proposal("sess-x", payload)
        pid2 = row2["id"]
        dismiss = await api_client.post(f"/api/v1/goals/proposals/{pid2}/dismiss")
        assert dismiss.status_code == 200
        assert dismiss.json()["status"] == "dismissed"
        confirm3 = await api_client.post(f"/api/v1/goals/proposals/{pid2}/confirm")
        assert confirm3.status_code == 409

    @pytest.mark.asyncio()
    async def test_proposal_preview_endpoint(self, api_client, monkeypatch):
        from backend.services import goal_proposal_service as proposal_svc

        async def fake_plan(request_text: str):
            return [{"task_id": "t1", "description": f"步骤（{request_text[:6]}）"}]

        monkeypatch.setattr(proposal_svc, "preview_plan_steps", fake_plan)
        resp = await api_client.post(
            "/api/v1/goals/proposals/preview",
            json={
                "name": "预览目标",
                "description": "预览描述内容",
                "checkpoints": [
                    {"type": "file", "description": "文件存在", "file_path": "a"}
                ],
                "quality_gates": [{"command": "pytest -q"}],
                "generate_plan": True,
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["plan"] == [{"task_id": "t1", "description": "步骤（预览描述内容）"}]
        assert data["quality_gates"][0]["command"] == "pytest -q"
        assert data["checkpoints"][0]["description"] == "文件存在"
        assert isinstance(data["warnings"], list)
