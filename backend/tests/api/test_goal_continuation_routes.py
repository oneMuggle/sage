"""TEC M1 会话续跑端点集成测试。

覆盖三个端点：
- ``POST /api/v1/goals/{goal_id}/continue``：显式授权会话续跑
- ``POST /api/v1/goals/{goal_id}/disarm``：撤销授权（保留 durable 相位）
- ``GET  /api/v1/goals/{goal_id}/continuation``：查询续跑状态

驱动循环 ``GoalContinuationDriver._drive`` 在本文件内被替换为 ``AsyncMock``，
避免测试真的去跑目标回合（会打 LLM）。
"""

from __future__ import annotations

import asyncio
from typing import Optional
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from backend.main import app
from backend.services.goal_continuation_driver import (
    GoalContinuationDriver,
    reset_continuation_driver,
)

pytestmark = pytest.mark.integration

GOALS_URL = "/api/v1/goals"


@pytest.fixture()
async def client():
    """创建测试客户端"""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture(autouse=True)
def _clean_driver():
    """每个用例前后清掉驱动单例的进程内状态（armed / halted / inflight）。"""
    reset_continuation_driver()
    yield
    reset_continuation_driver()


@pytest.fixture()
def stub_drive():
    """替换驱动循环，避免测试真的执行目标回合。"""
    mock_drive = AsyncMock()
    with patch.object(GoalContinuationDriver, "_drive", new=mock_drive):
        yield mock_drive


async def _create_goal(client: AsyncClient, session_id: Optional[str] = None) -> str:
    """建一个目标并返回其 id。"""
    payload = {"name": "续跑目标", "description": "TEC M1 集成测试"}
    if session_id is not None:
        payload["session_id"] = session_id
    resp = await client.post(GOALS_URL, json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _settle() -> None:
    """让事件循环把已调度的驱动任务跑完（含 done 回调清理 inflight）。"""
    for _ in range(10):
        await asyncio.sleep(0.01)


class TestContinueEndpoint:
    """``POST /{goal_id}/continue``"""

    @pytest.mark.asyncio()
    async def test_continue_arms_session_and_returns_status(
        self, client, stub_drive
    ):
        goal_id = await _create_goal(client, session_id="sess-continue")

        resp = await client.post(f"{GOALS_URL}/{goal_id}/continue")

        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["goal_id"] == goal_id
        assert data["session_id"] == "sess-continue"
        assert data["phase"] == "active"
        assert data["armed"] is True

    @pytest.mark.asyncio()
    async def test_continue_schedules_a_drive(self, client, stub_drive):
        goal_id = await _create_goal(client, session_id="sess-schedule")

        await client.post(f"{GOALS_URL}/{goal_id}/continue")
        await _settle()

        assert stub_drive.await_count == 1

    @pytest.mark.asyncio()
    async def test_continue_unknown_goal_returns_404(self, client, stub_drive):
        resp = await client.post(f"{GOALS_URL}/goal-does-not-exist/continue")

        assert resp.status_code == 404
        assert "not found" in resp.json()["detail"].lower()

    @pytest.mark.asyncio()
    async def test_continue_goal_without_session_returns_400(
        self, client, stub_drive
    ):
        goal_id = await _create_goal(client)

        resp = await client.post(f"{GOALS_URL}/{goal_id}/continue")

        assert resp.status_code == 400
        assert "session" in resp.json()["detail"].lower()


class TestDisarmEndpoint:
    """``POST /{goal_id}/disarm``"""

    @pytest.mark.asyncio()
    async def test_disarm_clears_armed_but_keeps_phase(
        self, client, stub_drive
    ):
        goal_id = await _create_goal(client, session_id="sess-disarm")
        await client.post(f"{GOALS_URL}/{goal_id}/continue")

        resp = await client.post(f"{GOALS_URL}/{goal_id}/disarm")

        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["armed"] is False
        assert data["phase"] == "active"  # durable 相位保留

    @pytest.mark.asyncio()
    async def test_disarm_unknown_goal_returns_404(self, client, stub_drive):
        resp = await client.post(f"{GOALS_URL}/goal-nope/disarm")

        assert resp.status_code == 404


class TestContinuationStatusEndpoint:
    """``GET /{goal_id}/continuation``"""

    @pytest.mark.asyncio()
    async def test_status_before_continue_reports_not_armed(
        self, client, stub_drive
    ):
        goal_id = await _create_goal(client, session_id="sess-status")

        resp = await client.get(f"{GOALS_URL}/{goal_id}/continuation")

        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["armed"] is False
        assert data["phase"] is None  # 尚未 arm，无 durable 行
        assert data["session_id"] == "sess-status"

    @pytest.mark.asyncio()
    async def test_status_after_continue_reports_armed(
        self, client, stub_drive
    ):
        goal_id = await _create_goal(client, session_id="sess-armed")
        await client.post(f"{GOALS_URL}/{goal_id}/continue")
        await _settle()

        resp = await client.get(f"{GOALS_URL}/{goal_id}/continuation")

        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["armed"] is True
        assert data["phase"] == "active"
        assert data["inflight"] is False  # 驱动任务已结束

    @pytest.mark.asyncio()
    async def test_status_unknown_goal_returns_404(self, client, stub_drive):
        resp = await client.get(f"{GOALS_URL}/goal-nope/continuation")

        assert resp.status_code == 404

    @pytest.mark.asyncio()
    async def test_status_goal_without_session_returns_400(
        self, client, stub_drive
    ):
        goal_id = await _create_goal(client)

        resp = await client.get(f"{GOALS_URL}/{goal_id}/continuation")

        assert resp.status_code == 400
