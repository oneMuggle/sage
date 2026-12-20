"""虚拟项目（无工作目录）HTTP 集成测试。"""

from __future__ import annotations

from typing import AsyncIterator
from unittest.mock import patch

import httpx
import pytest
import pytest_asyncio

from backend.core.legacy.agent_state import AgentEvent, AgentState
from backend.data import database as database_module
from backend.data.database import Database
from backend.main import app


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> Database:
    test_db = Database(":memory:")
    test_db.init_db()
    monkeypatch.setattr(database_module, "_db", test_db)
    return test_db


@pytest_asyncio.fixture
async def client(db: Database) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as value:
        yield value


@pytest.mark.asyncio()
async def test_virtual_project_can_open_and_chat(client: httpx.AsyncClient) -> None:
    created = await client.post(
        "/api/v1/projects",
        json={"name": "虚拟研究项目", "project_type": "research"},
    )
    assert created.status_code == 200, created.text
    project = created.json()
    project_id = project["id"]
    assert project["path"] is None
    assert project["name"] == "虚拟研究项目"

    opened = await client.post(f"/api/v1/projects/{project_id}/open")
    assert opened.status_code == 200, opened.text
    session = opened.json()["session"]
    assert opened.json()["created"] is True
    assert session["project_id"] == project_id

    another = await client.post(f"/api/v1/projects/{project_id}/sessions")
    assert another.status_code == 201, another.text
    assert another.json()["session"]["project_id"] == project_id

    listed = (await client.get(f"/api/v1/projects/{project_id}/sessions")).json()
    assert listed["total"] == 2

    # 数据库类功能继续可用
    rules = await client.get(f"/api/v1/projects/{project_id}/rules")
    assert rules.status_code == 200, rules.text
    materials = await client.post(
        f"/api/v1/projects/{project_id}/materials",
        json={"content": "virtual project material"},
    )
    assert materials.status_code == 201, materials.text
    assert (
        await client.get(f"/api/v1/projects/{project_id}/materials")
    ).status_code == 200
    assert (
        await client.get(f"/api/v1/projects/{project_id}/milestones")
    ).status_code == 200
    playbook = await client.get(f"/api/v1/projects/{project_id}/playbook")
    assert playbook.status_code in (200, 404)

    # 目录能力明确返回 409，而不是 500
    for method, path, payload in (
        ("GET", f"/api/v1/projects/{project_id}/tree", None),
        ("GET", f"/api/v1/projects/{project_id}/location", None),
        ("POST", f"/api/v1/projects/{project_id}/bootstrap/scan", None),
        ("POST", f"/api/v1/projects/{project_id}/git/init", None),
        ("GET", f"/api/v1/projects/{project_id}/git-status", None),
        ("GET", f"/api/v1/projects/{project_id}/context-budget", None),
        ("GET", f"/api/v1/projects/{project_id}/charter", None),
        (
            "POST",
            f"/api/v1/projects/{project_id}/materials/from-file",
            {"relative_path": "notes.md"},
        ),
    ):
        response = await client.request(method, path, json=payload)
        assert response.status_code == 409, (method, path, response.text)
        assert response.json()["detail"]["code"] == "project_path_unset"

    deleted = await client.delete(f"/api/v1/projects/{project_id}")
    assert deleted.status_code == 200
    assert (await client.get(f"/api/v1/sessions/{session['id']}")).json()[
        "project_id"
    ] is None


@pytest.mark.asyncio()
async def test_virtual_project_session_can_chat(client: httpx.AsyncClient) -> None:
    created = await client.post(
        "/api/v1/projects",
        json={"name": "虚拟对话项目", "project_type": "personal"},
    )
    project_id = created.json()["id"]
    opened = await client.post(f"/api/v1/projects/{project_id}/open")
    session_id = opened.json()["session"]["id"]
    calls = []

    async def mock_run_loop(messages, **kwargs):
        calls.append([dict(message) for message in messages])
        yield AgentEvent(state=AgentState.THINKING, iteration=0)

    with patch("backend.api.legacy_routes.SageAgent") as mock_agent:
        mock_agent.return_value.run_loop = mock_run_loop
        response = await client.post(
            "/api/v1/chat/stream",
            json={"session_id": session_id, "message": "你好"},
        )
        assert response.status_code == 200, response.text
        stream_id = response.json()["streamId"]
        attached = await client.get(f"/api/v1/chat/stream/{stream_id}")
        assert attached.status_code == 200, attached.text

    assert len(calls) == 1
    assert any(
        message.get("role") == "system" for message in calls[0]
    )
