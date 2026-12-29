"""v57 目标生命周期 P1 —— REST 集成测试（append-checkpoints 端点）。"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient


@pytest.fixture()
async def api_client():
    from backend.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.mark.integration()
class TestAppendCheckpointsRoute:
    @pytest.mark.asyncio()
    async def test_append_ok_and_digest_refreshed(self, api_client):
        create = await api_client.post(
            "/api/v1/goals",
            json={"name": "p1 append", "description": "p1 append"},
        )
        goal_id = create.json()["id"]
        old_digest = create.json()["approved_digest"]

        resp = await api_client.post(
            f"/api/v1/goals/{goal_id}/checkpoints",
            json={
                "checkpoints": [
                    {"type": "custom", "description": "追加验收项 A"},
                ]
            },
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert len(data["checkpoints"]) == 1
        assert data["checkpoints"][0]["description"] == "追加验收项 A"
        assert data["approved_digest"] != old_digest

    @pytest.mark.asyncio()
    async def test_empty_list_is_400(self, api_client):
        create = await api_client.post(
            "/api/v1/goals",
            json={"name": "p1 empty", "description": "p1 empty"},
        )
        goal_id = create.json()["id"]
        resp = await api_client.post(
            f"/api/v1/goals/{goal_id}/checkpoints", json={"checkpoints": []}
        )
        assert resp.status_code == 400

    @pytest.mark.asyncio()
    async def test_terminal_goal_is_400(self, api_client):
        create = await api_client.post(
            "/api/v1/goals",
            json={"name": "p1 term", "description": "p1 term"},
        )
        goal_id = create.json()["id"]
        await api_client.post(f"/api/v1/goals/{goal_id}/cancel")
        resp = await api_client.post(
            f"/api/v1/goals/{goal_id}/checkpoints",
            json={"checkpoints": [{"type": "custom", "description": "x"}]},
        )
        assert resp.status_code == 400

    @pytest.mark.asyncio()
    async def test_invalid_checkpoint_is_422(self, api_client):
        create = await api_client.post(
            "/api/v1/goals",
            json={"name": "p1 invalid", "description": "p1 invalid"},
        )
        goal_id = create.json()["id"]
        resp = await api_client.post(
            f"/api/v1/goals/{goal_id}/checkpoints",
            json={"checkpoints": [{"type": "command", "description": "缺命令"}]},
        )
        assert resp.status_code == 422
