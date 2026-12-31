"""
闲时自主目标执行系统 — API 集成测试

测试 REST API 端点:
- GET/POST/PUT/DELETE /api/v1/goals
- POST /api/v1/goals/{id}/start|pause|cancel
- GET /api/v1/goals/{id}/report
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from backend.main import app

pytestmark = pytest.mark.integration


@pytest.fixture()
async def client():
    """创建测试客户端"""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


class TestGoalsCRUD:
    """CRUD 端点测试"""

    @pytest.mark.asyncio()
    async def test_create_goal(self, client):
        """测试创建目标"""
        payload = {
            "name": "Test Goal",
            "description": "Test description for autonomous goal",
        }
        resp = await client.post("/api/v1/goals", json=payload)
        assert resp.status_code == 201
        data = resp.json()
        assert data["name"] == "Test Goal"
        assert data["description"] == "Test description for autonomous goal"
        assert data["status"] == "pending"
        assert data["id"].startswith("goal_")

    @pytest.mark.asyncio()
    async def test_create_goal_with_options(self, client):
        """测试创建目标（带时间窗口和预算）"""
        payload = {
            "name": "Night Task",
            "description": "Run during off-peak hours",
            "time_window": {
                "off_peak_start": "23:00",
                "off_peak_end": "05:00",
                "weekends_off_peak": True,
            },
            "budget": {
                "max_rounds": 5,
                "max_hours": 4.0,
                "max_tokens": 500000,
            },
        }
        resp = await client.post("/api/v1/goals", json=payload)
        assert resp.status_code == 201
        data = resp.json()
        assert data["time_window"]["off_peak_start"] == "23:00"
        assert data["budget"]["max_rounds"] == 5

    @pytest.mark.asyncio()
    async def test_create_conditional_goal_requires_conditions(self, client):
        payload = {
            "name": "Empty Idle Goal",
            "description": "must not be accepted without a gate",
            "trigger_mode": "conditional",
            "execution_conditions": [],
        }
        resp = await client.post("/api/v1/goals", json=payload)
        assert resp.status_code == 422
        assert "at least one execution condition" in resp.text

    @pytest.mark.asyncio()
    async def test_create_conditional_goal_persists_conditions(self, client):
        payload = {
            "name": "Idle Goal",
            "description": "wait for user idle and night window",
            "trigger_mode": "conditional",
            "execution_conditions": [
                {"type": "idle", "params": {"min_idle_minutes": 15}},
                {
                    "type": "time_window",
                    "params": {"start": "22:00", "end": "06:00"},
                },
            ],
        }
        resp = await client.post("/api/v1/goals", json=payload)
        assert resp.status_code == 201
        data = resp.json()
        assert data["trigger_mode"] == "conditional"
        assert data["execution_conditions"] == payload["execution_conditions"]

    @pytest.mark.asyncio()
    async def test_update_rejects_clearing_conditional_goal_conditions(self, client):
        create_resp = await client.post(
            "/api/v1/goals",
            json={
                "name": "Idle Goal",
                "description": "keep a gate",
                "trigger_mode": "conditional",
                "execution_conditions": [
                    {"type": "idle", "params": {"min_idle_minutes": 15}}
                ],
            },
        )
        goal_id = create_resp.json()["id"]
        resp = await client.put(
            f"/api/v1/goals/{goal_id}",
            json={"execution_conditions": []},
        )
        assert resp.status_code == 422
        detail = await client.get(f"/api/v1/goals/{goal_id}")
        assert detail.json()["execution_conditions"]

    @pytest.mark.asyncio()
    async def test_list_goals(self, client):
        """测试列出目标"""
        # 先创建两个
        await client.post("/api/v1/goals", json={"name": "Goal A", "description": "A"})
        await client.post("/api/v1/goals", json={"name": "Goal B", "description": "B"})

        resp = await client.get("/api/v1/goals")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] >= 2
        assert len(data["items"]) >= 2

    @pytest.mark.asyncio()
    async def test_list_goals_filter_status(self, client):
        """测试按状态过滤"""
        # 创建一个 pending 目标
        await client.post(
            "/api/v1/goals", json={"name": "Filter Test", "description": "Test"}
        )

        resp = await client.get("/api/v1/goals?status=pending")
        assert resp.status_code == 200
        data = resp.json()
        assert all(item["status"] == "pending" for item in data["items"])

    @pytest.mark.asyncio()
    async def test_get_goal(self, client):
        """测试获取目标详情"""
        create_resp = await client.post(
            "/api/v1/goals", json={"name": "Get Test", "description": "Test"}
        )
        goal_id = create_resp.json()["id"]

        resp = await client.get(f"/api/v1/goals/{goal_id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["id"] == goal_id
        assert data["name"] == "Get Test"

    @pytest.mark.asyncio()
    async def test_get_goal_not_found(self, client):
        """测试获取不存在目标"""
        resp = await client.get("/api/v1/goals/goal_nonexistent")
        assert resp.status_code == 404

    @pytest.mark.asyncio()
    async def test_update_goal(self, client):
        """测试更新目标"""
        create_resp = await client.post(
            "/api/v1/goals", json={"name": "Original", "description": "Original desc"}
        )
        goal_id = create_resp.json()["id"]

        resp = await client.put(
            f"/api/v1/goals/{goal_id}",
            json={"name": "Updated", "description": "Updated desc"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "Updated"
        assert data["description"] == "Updated desc"

    @pytest.mark.asyncio()
    async def test_delete_goal(self, client):
        """测试删除目标"""
        create_resp = await client.post(
            "/api/v1/goals", json={"name": "Delete Me", "description": "Test"}
        )
        goal_id = create_resp.json()["id"]

        resp = await client.delete(f"/api/v1/goals/{goal_id}")
        assert resp.status_code == 204

        # 确认已删除
        resp = await client.get(f"/api/v1/goals/{goal_id}")
        assert resp.status_code == 404


class TestGoalsExecutionControl:
    """执行控制端点测试"""

    @pytest.mark.asyncio()
    async def test_start_goal(self, client):
        """测试启动目标"""
        create_resp = await client.post(
            "/api/v1/goals", json={"name": "Start Test", "description": "Test"}
        )
        goal_id = create_resp.json()["id"]

        resp = await client.post(f"/api/v1/goals/{goal_id}/start")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "running"

    @pytest.mark.asyncio()
    async def test_start_goal_not_found(self, client):
        """测试启动不存在目标"""
        resp = await client.post("/api/v1/goals/goal_nonexistent/start")
        assert resp.status_code == 400

    @pytest.mark.asyncio()
    async def test_pause_goal(self, client):
        """测试暂停目标"""
        from backend.data.goal_repository import GoalRepository
        from backend.domain.autonomous_goals import GoalStatus

        create_resp = await client.post(
            "/api/v1/goals", json={"name": "Pause Test", "description": "Test"}
        )
        goal_id = create_resp.json()["id"]

        # v56：PUT status 直写已移除；直接经仓储设为 running（避免后台
        # _execute_loop 干扰），模拟"运行中被暂停"的状态前提。
        repo = GoalRepository()
        goal = repo.get(goal_id)
        goal.status = GoalStatus.RUNNING
        repo.update(goal)

        # 再暂停
        resp = await client.post(f"/api/v1/goals/{goal_id}/pause")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "paused"

    @pytest.mark.asyncio()
    async def test_cancel_goal(self, client):
        """测试取消目标"""
        create_resp = await client.post(
            "/api/v1/goals", json={"name": "Cancel Test", "description": "Test"}
        )
        goal_id = create_resp.json()["id"]

        resp = await client.post(f"/api/v1/goals/{goal_id}/cancel")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "cancelled"


class TestGoalsReport:
    """报告端点测试"""

    @pytest.mark.asyncio()
    async def test_get_report(self, client):
        """测试获取执行报告"""
        create_resp = await client.post(
            "/api/v1/goals", json={"name": "Report Test", "description": "Test"}
        )
        goal_id = create_resp.json()["id"]

        resp = await client.get(f"/api/v1/goals/{goal_id}/report")
        assert resp.status_code == 200
        data = resp.json()
        assert data["goal_id"] == goal_id
        assert data["goal_name"] == "Report Test"
        assert data["total_rounds"] == 0

    @pytest.mark.asyncio()
    async def test_get_report_not_found(self, client):
        """测试获取不存在目标的报告"""
        resp = await client.get("/api/v1/goals/goal_nonexistent/report")
        assert resp.status_code == 404


class TestGoalsValidation:
    """输入验证测试"""

    @pytest.mark.asyncio()
    async def test_create_goal_missing_name(self, client):
        """测试缺少名称"""
        resp = await client.post(
            "/api/v1/goals", json={"description": "No name"}
        )
        assert resp.status_code == 422

    @pytest.mark.asyncio()
    async def test_create_goal_missing_description(self, client):
        """测试缺少描述"""
        resp = await client.post("/api/v1/goals", json={"name": "No desc"})
        assert resp.status_code == 422

    @pytest.mark.asyncio()
    async def test_create_goal_invalid_budget(self, client):
        """测试无效预算"""
        resp = await client.post(
            "/api/v1/goals",
            json={
                "name": "Test",
                "description": "Test",
                "budget": {"max_rounds": -1},
            },
        )
        assert resp.status_code == 422

    @pytest.mark.asyncio()
    async def test_list_goals_invalid_status(self, client):
        """测试无效状态过滤"""
        resp = await client.get("/api/v1/goals?status=invalid_status")
        assert resp.status_code == 400


class TestGoalsP3Routes:
    """P3：G19 事件条件校验 / G20 contract.evidence / G21 收件箱路由"""

    @pytest.mark.asyncio()
    async def test_create_conditional_goal_with_file_and_task_conditions(
        self, client
    ):
        payload = {
            "name": "事件触发目标",
            "description": "文件落地或定时任务成功后执行",
            "trigger_mode": "conditional",
            "execution_conditions": [
                {
                    "type": "file",
                    "params": {
                        "path": "reports/final.pdf",
                        "mode": "modified_within",
                        "within_minutes": 30,
                    },
                },
                {
                    "type": "task",
                    "params": {"task_id": "task-nightly-1", "within_minutes": 120},
                },
            ],
        }
        resp = await client.post("/api/v1/goals", json=payload)
        assert resp.status_code == 201
        data = resp.json()
        assert data["trigger_mode"] == "conditional"
        assert data["execution_conditions"] == payload["execution_conditions"]

    @pytest.mark.asyncio()
    async def test_create_goal_rejects_invalid_file_condition(self, client):
        base = {
            "name": "非法文件条件",
            "description": "should be rejected",
            "trigger_mode": "conditional",
        }
        bad_params = (
            {"mode": "exists"},  # 缺 path
            {"path": "x.txt", "mode": "bogus"},
            {"path": "x.txt", "mode": "modified_within", "within_minutes": 0},
        )
        for params in bad_params:
            resp = await client.post(
                "/api/v1/goals",
                json={
                    **base,
                    "execution_conditions": [{"type": "file", "params": params}],
                },
            )
            assert resp.status_code == 422, params

    @pytest.mark.asyncio()
    async def test_create_goal_rejects_invalid_task_condition(self, client):
        base = {
            "name": "非法任务条件",
            "description": "should be rejected",
            "trigger_mode": "conditional",
        }
        bad_params = (
            {"within_minutes": 120},  # 缺 task_id
            {"task_id": "   ", "within_minutes": 120},
            {"task_id": "t-1", "within_minutes": 99999},
        )
        for params in bad_params:
            resp = await client.post(
                "/api/v1/goals",
                json={
                    **base,
                    "execution_conditions": [{"type": "task", "params": params}],
                },
            )
            assert resp.status_code == 422, params

    @pytest.mark.asyncio()
    async def test_create_goal_persists_contract_evidence(self, client):
        evidence = (
            "file reports/final.pdf\n"
            "cmd pytest -q tests/final_test.py\n"
            "人工确认口吻"
        )
        payload = {
            "name": "契约目标",
            "description": "带外部证据要求",
            "contract": {"outcome": "生成最终报告", "evidence": evidence},
        }
        resp = await client.post("/api/v1/goals", json=payload)
        assert resp.status_code == 201
        data = resp.json()
        assert data["contract"]["outcome"] == "生成最终报告"
        assert data["contract"]["evidence"] == evidence
        # 回读一致
        detail = await client.get(f"/api/v1/goals/{data['id']}")
        assert detail.status_code == 200
        assert detail.json()["contract"]["evidence"] == evidence

    @pytest.mark.asyncio()
    async def test_goal_inbox_route(self, client):
        resp = await client.get("/api/v1/goals/inbox")
        assert resp.status_code == 200
        data = resp.json()
        assert "generated_at" in data
        assert "recovery" in data
        counts = data["counts"]
        for key in (
            "awaiting_acceptance",
            "needs_attention",
            "recovered",
            "recent_completed",
        ):
            assert key in counts
            assert isinstance(data[key], list)
        assert counts["total"] == (
            counts["awaiting_acceptance"]
            + counts["needs_attention"]
            + counts["recovered"]
            + counts["recent_completed"]
        )

    @pytest.mark.asyncio()
    async def test_goal_inbox_rejects_bad_recent_days(self, client):
        resp = await client.get("/api/v1/goals/inbox?recent_days=0")
        assert resp.status_code == 422


class TestGoalsP4Routes:
    """G23/G24 路由：收件箱条目 actions 字段 + 恢复历史端点。"""

    @pytest.mark.asyncio()
    async def test_goal_inbox_items_include_actions(self, client):
        resp = await client.get("/api/v1/goals/inbox")
        assert resp.status_code == 200
        data = resp.json()
        for bucket in (
            "awaiting_acceptance",
            "needs_attention",
            "recovered",
            "recent_completed",
        ):
            assert isinstance(data[bucket], list)
            for item in data[bucket]:
                assert isinstance(item["actions"], list)

    @pytest.mark.asyncio()
    async def test_goal_recovery_history_route(
        self, client, monkeypatch, tmp_path
    ):
        import json

        from backend.services import task_recovery

        history_file = tmp_path / "goal_recovery_reports.json"
        history_file.write_text(
            json.dumps(
                [
                    {
                        "recovered_at": "2026-12-31T08:00:00+00:00",
                        "goals": [],
                        "orphaned_rounds": [],
                    },
                    {
                        "recovered_at": "2026-12-31T07:00:00+00:00",
                        "goals": [],
                        "orphaned_rounds": [],
                    },
                ]
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            task_recovery, "_default_history_path", lambda: history_file
        )
        resp = await client.get("/api/v1/goals/recovery/history?limit=1")
        assert resp.status_code == 200
        data = resp.json()
        assert data["count"] == 1
        assert data["items"][0]["recovered_at"] == "2026-12-31T08:00:00+00:00"

    @pytest.mark.asyncio()
    async def test_goal_recovery_history_rejects_bad_limit(self, client):
        for bad in ("0", "51"):
            resp = await client.get(f"/api/v1/goals/recovery/history?limit={bad}")
            assert resp.status_code == 422
