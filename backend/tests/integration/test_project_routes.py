"""Integration tests for the projects registry HTTP routes (项目模块 P1)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import AsyncIterator

import httpx
import pytest
import pytest_asyncio

from backend.data import database as database_module
from backend.data.database import Database
from backend.main import app


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> Database:
    test_db = Database(":memory:")
    test_db.init_db()
    monkeypatch.setattr(database_module, "_db", test_db)
    return test_db


@pytest.fixture()
def conn(db: Database) -> sqlite3.Connection:
    return db.get_connection()


@pytest.fixture()
def project_dir(tmp_path: Path) -> Path:
    path = tmp_path / "demo-project"
    path.mkdir()
    return path


@pytest_asyncio.fixture()
async def client(db: Database) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as value:
        yield value


async def _register(client: httpx.AsyncClient, path: Path) -> dict:
    response = await client.post("/api/v1/projects", json={"path": str(path)})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio()
async def test_list_projects_empty(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/projects")
    assert response.status_code == 200
    body = response.json()
    assert body["projects"] == []
    assert body["total"] == 0
    assert body["has_more"] is False


@pytest.mark.asyncio()
async def test_register_project_is_idempotent_by_path(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    first = await _register(client, project_dir)
    assert first["name"] == "demo-project"
    assert Path(first["path"]).is_absolute()

    # 同一目录重复登记 → 幂等（同一行，不新增）
    second = await _register(client, project_dir)
    assert second["id"] == first["id"]

    listed = (await client.get("/api/v1/projects")).json()["projects"]
    assert len(listed) == 1
    assert listed[0]["session_count"] == 0
    assert listed[0]["last_session_id"] is None


@pytest.mark.asyncio()
async def test_register_rejects_missing_directory(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    response = await client.post(
        "/api/v1/projects", json={"path": str(tmp_path / "does-not-exist")}
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_workspace_path"


@pytest.mark.asyncio()
async def test_remove_project_then_404(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    project = await _register(client, project_dir)
    response = await client.delete(f"/api/v1/projects/{project['id']}")
    assert response.status_code == 200
    assert response.json() == {"removed": True}

    again = await client.delete(f"/api/v1/projects/{project['id']}")
    assert again.status_code == 404
    assert again.json()["detail"]["code"] == "project_not_found"


@pytest.mark.asyncio()
async def test_open_project_binds_session_and_reuses_it(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    project = await _register(client, project_dir)

    first = await client.post(f"/api/v1/projects/{project['id']}/open")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["created"] is True
    assert body["session"]["title"] == "demo-project"
    session_id = body["session"]["id"]

    # 打开即绑定：会话工作区 = 项目目录
    binding = await client.get(f"/api/v1/sessions/{session_id}/workspace")
    assert binding.status_code == 200
    assert binding.json()["binding"]["workspace_path"] == str(project_dir.resolve())

    # 再次打开 → 复用最近会话，不新建
    second = await client.post(f"/api/v1/projects/{project['id']}/open")
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert second.json()["session"]["id"] == session_id

    listed = (await client.get("/api/v1/projects")).json()["projects"]
    assert listed[0]["session_count"] == 1
    assert listed[0]["last_session_id"] == session_id


@pytest.mark.asyncio()
async def test_project_sessions_listing(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    project = await _register(client, project_dir)
    opened = await client.post(f"/api/v1/projects/{project['id']}/open")
    session_id = opened.json()["session"]["id"]

    response = await client.get(f"/api/v1/projects/{project['id']}/sessions")
    assert response.status_code == 200
    sessions = response.json()["sessions"]
    assert [s["id"] for s in sessions] == [session_id]


@pytest.mark.asyncio()
async def test_list_projects_filters_archived_and_paginates(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    first_dir = tmp_path / "first-project"
    second_dir = tmp_path / "second-project"
    third_dir = tmp_path / "third-project"
    first_dir.mkdir()
    second_dir.mkdir()
    third_dir.mkdir()
    first = await _register(client, first_dir)
    await _register(client, second_dir)
    await _register(client, third_dir)

    archived = await client.patch(
        f"/api/v1/projects/{first['id']}", json={"status": "archived"}
    )
    assert archived.status_code == 200, archived.text

    active = (await client.get("/api/v1/projects")).json()
    assert active["total"] == 2
    assert active["has_more"] is False
    assert [item["id"] for item in active["projects"]] != [first["id"]]

    archived_page = (
        await client.get("/api/v1/projects", params={"status": "archived"})
    ).json()
    assert archived_page["total"] == 1
    assert [item["id"] for item in archived_page["projects"]] == [first["id"]]

    page = (
        await client.get(
            "/api/v1/projects",
            params={"status": "active", "limit": 1, "offset": 0},
        )
    ).json()
    assert len(page["projects"]) == 1
    assert page["total"] == 2
    assert page["has_more"] is True


@pytest.mark.asyncio()
async def test_get_project_and_rename(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    project = await _register(client, project_dir)
    detail = await client.get(f"/api/v1/projects/{project['id']}")
    assert detail.status_code == 200
    assert detail.json()["id"] == project["id"]

    renamed = await client.patch(
        f"/api/v1/projects/{project['id']}", json={"name": "年度报告"}
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "年度报告"
    assert (await client.get("/api/v1/projects")).json()["projects"][0]["name"] == "年度报告"

    opened = await client.post(f"/api/v1/projects/{project['id']}/sessions")
    assert opened.json()["session"]["title"] == "年度报告"

    empty = await client.patch(
        f"/api/v1/projects/{project['id']}", json={"name": "  "}
    )
    assert empty.status_code == 400
    assert empty.json()["detail"]["code"] == "invalid_project_name"


@pytest.mark.asyncio()
async def test_project_sessions_search_and_paginate(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    project = await _register(client, project_dir)
    for _ in range(3):
        response = await client.post(f"/api/v1/projects/{project['id']}/sessions")
        assert response.status_code == 201

    page = (
        await client.get(
            f"/api/v1/projects/{project['id']}/sessions",
            params={"limit": 2, "offset": 0},
        )
    ).json()
    assert len(page["sessions"]) == 2
    assert page["total"] == 3
    assert page["has_more"] is True

    empty_search = (
        await client.get(
            f"/api/v1/projects/{project['id']}/sessions",
            params={"q": "不存在的标题"},
        )
    ).json()
    assert empty_search["sessions"] == []
    assert empty_search["total"] == 0


@pytest.mark.asyncio()
async def test_open_project_with_missing_directory_returns_410(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    project = await _register(client, project_dir)
    shutil.rmtree(project_dir)

    response = await client.post(f"/api/v1/projects/{project['id']}/open")
    assert response.status_code == 410
    assert response.json()["detail"]["code"] == "project_path_missing"

    # 清单仍保留该项目（用户决定移除或重选目录）
    listed = (await client.get("/api/v1/projects")).json()["projects"]
    assert len(listed) == 1


@pytest.mark.asyncio()
async def test_remove_project_keeps_bound_sessions(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    """移除项目只删注册行：会话与其工作区绑定不受影响。"""
    project = await _register(client, project_dir)
    opened = await client.post(f"/api/v1/projects/{project['id']}/open")
    session_id = opened.json()["session"]["id"]

    await client.delete(f"/api/v1/projects/{project['id']}")

    binding = await client.get(f"/api/v1/sessions/{session_id}/workspace")
    assert binding.status_code == 200
    assert binding.json()["binding"] is not None


@pytest.mark.asyncio()
async def test_project_location_returns_resolved_path(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    project = await _register(client, project_dir)
    response = await client.get(f"/api/v1/projects/{project['id']}/location")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == project["id"]
    assert Path(body["path"]) == project_dir.resolve()


@pytest.mark.asyncio()
async def test_project_location_missing_directory_returns_410(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    project = await _register(client, project_dir)
    shutil.rmtree(project_dir)
    response = await client.get(f"/api/v1/projects/{project['id']}/location")
    assert response.status_code == 410
    assert response.json()["detail"]["code"] == "project_path_missing"


@pytest.mark.asyncio()
async def test_project_location_unknown_project_returns_404(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/api/v1/projects/does-not-exist/location")
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "project_not_found"


@pytest.mark.asyncio()
async def test_bootstrap_preview_returns_suggestions(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    (project_dir / "main.py").write_text("print('hi')", encoding="utf-8")
    project = await _register(client, project_dir)

    response = await client.post(
        f"/api/v1/projects/{project['id']}/bootstrap/preview",
        json={"use_llm": False},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["project"]["id"] == project["id"]
    assert "git_init" in body["suggestions"]
    assert "sage_md" in body["suggestions"]
    assert body["llm_available"] is False


@pytest.mark.asyncio()
async def test_bootstrap_scan_and_suggest_endpoints(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    (project_dir / "main.py").write_text("print('hi')", encoding="utf-8")
    project = await _register(client, project_dir)

    scan = await client.post(f"/api/v1/projects/{project['id']}/bootstrap/scan")
    assert scan.status_code == 200, scan.text
    scan_body = scan.json()
    assert scan_body["project"]["id"] == project["id"]
    assert "existing" in scan_body["scan"]
    assert "suggestions" not in scan_body

    suggest = await client.post(
        f"/api/v1/projects/{project['id']}/bootstrap/suggest",
        json={"use_llm": False},
    )
    assert suggest.status_code == 200, suggest.text
    suggest_body = suggest.json()
    assert "git_init" in suggest_body["suggestions"]
    assert "sage_md" in suggest_body["suggestions"]
    assert suggest_body["llm_available"] is False
    assert suggest_body["rule_source"] == "template"


@pytest.mark.asyncio()
async def test_bootstrap_apply_is_idempotent(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    project = await _register(client, project_dir)
    payload = {
        "metadata": {"description": "bootstrapped"},
        "sage_md": True,
        "sage_md_content": "# Boot SAGE",
        "rules": [
            {"category": "coding_style", "content": "Rule A", "priority": 8}
        ],
        "milestones": [{"title": "M1"}],
    }

    first = await client.post(
        f"/api/v1/projects/{project['id']}/bootstrap/apply", json=payload
    )
    assert first.status_code == 200, first.text
    assert "sage_md" in first.json()["applied"]
    assert "rule" in first.json()["applied"]
    assert "milestones" in first.json()["applied"]
    assert (project_dir / "SAGE.md").read_text(encoding="utf-8") == "# Boot SAGE"

    second = await client.post(
        f"/api/v1/projects/{project['id']}/bootstrap/apply", json=payload
    )
    assert second.status_code == 200, second.text
    assert "rule" in second.json()["skipped"]
    assert (project_dir / "SAGE.md").read_text(encoding="utf-8") == "# Boot SAGE"


@pytest.mark.asyncio()
async def test_git_init_endpoint_never_errors_without_git(
    client: httpx.AsyncClient, project_dir: Path
) -> None:
    project = await _register(client, project_dir)
    response = await client.post(f"/api/v1/projects/{project['id']}/git/init")
    assert response.status_code == 200, response.text
    body = response.json()
    assert "initialized" in body
    assert "git_available" in body


@pytest.mark.asyncio()
async def test_wiki_generate_falls_back_without_llm(
    client: httpx.AsyncClient,
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.services.project_wiki_generator import ProjectWikiGenerator

    (project_dir / "main.py").write_text("print('hi')", encoding="utf-8")
    project = await _register(client, project_dir)
    monkeypatch.setattr(
        ProjectWikiGenerator,
        "available",
        property(lambda _self: False),
    )
    assert ProjectWikiGenerator().available is False

    response = await client.post(
        f"/api/v1/projects/{project['id']}/ai/wiki/generate",
        json={"incremental": False},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["pages_generated"] >= 1
    assert (project_dir / "wiki" / "architecture" / "overview.md").is_file()


@pytest.mark.asyncio()
async def test_project_membership_is_explicit_and_movable(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    from backend.data.database import get_database
    from backend.office.session_workspace import bind_session_workspace

    first_dir = tmp_path / "first-project"
    second_dir = tmp_path / "second-project"
    other_ws = tmp_path / "other-workspace"
    for path in (first_dir, second_dir, other_ws):
        path.mkdir()
    first = await _register(client, first_dir)
    second = await _register(client, second_dir)

    created = await client.post(f"/api/v1/projects/{first['id']}/sessions")
    assert created.status_code == 201, created.text
    session = created.json()["session"]
    session_id = session["id"]
    assert session["project_id"] == first["id"]

    # 工作区换绑不影响项目归属（成员关系是独立轴）
    bind_session_workspace(
        get_database().get_connection(),
        session_id,
        str(other_ws.resolve()),
    )
    listed = (await client.get(f"/api/v1/projects/{first['id']}/sessions")).json()
    assert [item["id"] for item in listed["sessions"]] == [session_id]

    moved = await client.patch(
        f"/api/v1/sessions/{session_id}", json={"project_id": second["id"]}
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["project_id"] == second["id"]
    assert (await client.get(f"/api/v1/projects/{first['id']}/sessions")).json()[
        "sessions"
    ] == []
    assert [
        item["id"]
        for item in (await client.get(f"/api/v1/projects/{second['id']}/sessions")).json()[
            "sessions"
        ]
    ] == [session_id]

    removed = await client.patch(
        f"/api/v1/sessions/{session_id}", json={"project_id": None}
    )
    assert removed.status_code == 200, removed.text
    assert removed.json()["project_id"] is None
    assert (await client.get(f"/api/v1/projects/{second['id']}/sessions")).json()[
        "sessions"
    ] == []

    unknown = await client.patch(
        f"/api/v1/sessions/{session_id}", json={"project_id": "not-a-project"}
    )
    assert unknown.status_code == 404

    # 删除项目：会话保留，归属清空
    await client.patch(
        f"/api/v1/sessions/{session_id}", json={"project_id": second["id"]}
    )
    deleted = await client.delete(f"/api/v1/projects/{second['id']}")
    assert deleted.status_code == 200
    session_after = await client.get(f"/api/v1/sessions/{session_id}")
    assert session_after.status_code == 200
    assert session_after.json()["project_id"] is None
