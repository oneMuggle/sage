"""草稿多版本留痕测试（store 快照 + draft_router 端点）。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.data.database import Database
from backend.research_writing.models import WritingSession, WritingSessionStatus
from backend.research_writing.router import create_writing_router
from backend.research_writing.store import WritingSessionRepository

pytestmark = pytest.mark.unit

BASE = "/api/v1/research-writing"


def _dt(day: int) -> datetime:
    return datetime(2026, 12, day, 0, tzinfo=timezone.utc)  # noqa: UP017


def _make_session(**overrides) -> WritingSession:
    defaults = {
        "id": uuid.uuid4(),
        "workspace_id": None,
        "workspace_path": "/tmp/ws",
        "ideation_session_id": None,
        "passport_dir": None,
        "template_id": None,
        "title": "测试论文",
        "status": WritingSessionStatus.DRAFTING,
        "outline": None,
        "created_at": _dt(1),
        "updated_at": _dt(1),
    }
    defaults.update(overrides)
    return WritingSession(**defaults)


@pytest.fixture()
def repo(tmp_path: Path):
    database = Database(str(tmp_path / "writing.db"))
    database.init_db()
    repository = WritingSessionRepository(database)
    repository.ensure_schema()
    try:
        yield repository
    finally:
        database.close()


def test_update_session_snapshots_draft_changes(repo) -> None:
    import dataclasses

    session = _make_session()
    repo.create(session)
    assert repo.list_draft_versions(session.id) == []

    # 空草稿不产生快照
    repo.update_session(_make_session(id=session.id, draft=""))
    assert repo.list_draft_versions(session.id) == []

    repo.update_session(dataclasses.replace(repo.get(session.id), draft="第一版内容"))
    # 相同草稿再写一次 → 不产生新版本
    repo.update_session(dataclasses.replace(repo.get(session.id), draft="第一版内容"))
    repo.update_session(dataclasses.replace(repo.get(session.id), draft="第二版内容"))

    versions = repo.list_draft_versions(session.id)
    assert [row["version"] for row in versions] == [2, 1]
    assert versions[0]["char_count"] == len("第二版内容")
    detail = repo.get_draft_version(session.id, 1)
    assert detail is not None
    assert detail["draft"] == "第一版内容"
    assert repo.get_draft_version(session.id, 99) is None


@pytest.fixture()
def env(tmp_path: Path):
    database = Database(str(tmp_path / "writing.db"))
    database.init_db()
    repo = WritingSessionRepository(database)
    repo.ensure_schema()
    writer = SimpleNamespace(llm=None)
    app = FastAPI()
    app.include_router(
        create_writing_router(
            lambda: repo,
            lambda: None,
            lambda: None,
            section_writer_factory=lambda: writer,
        )
    )
    client = TestClient(app)
    try:
        yield {"client": client, "repo": repo}
    finally:
        database.close()


def test_draft_versions_endpoints_list_get_restore(env) -> None:
    import dataclasses

    client = env["client"]
    repo = env["repo"]
    resp = client.post(
        f"{BASE}/sessions/import",
        json={
            "workspace_path": "/tmp/ws-import",
            "draft": "# 标题\n\n第一版草稿。",
            "title": "导入稿",
        },
    )
    assert resp.status_code == 200, resp.text
    session_id = resp.json()["id"]

    session = repo.get(uuid.UUID(session_id))
    repo.update_session(dataclasses.replace(session, draft="# 标题\n\n第二版草稿。"))

    listed = client.get(f"{BASE}/sessions/{session_id}/draft-versions")
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert [v["version"] for v in body["versions"]] == [2, 1]

    detail = client.get(f"{BASE}/sessions/{session_id}/draft-versions/1")
    assert detail.status_code == 200
    assert "第一版草稿" in detail.json()["draft"]
    assert (
        client.get(f"{BASE}/sessions/{session_id}/draft-versions/99").status_code
        == 404
    )

    restored = client.post(
        f"{BASE}/sessions/{session_id}/draft-versions/1/restore"
    )
    assert restored.status_code == 200, restored.text
    assert "第一版草稿" in restored.json()["draft"]
    # 恢复也留痕：新版本 3 内容与版本 1 相同，旧版本不被覆盖。
    versions = repo.list_draft_versions(uuid.UUID(session_id))
    assert [v["version"] for v in versions] == [3, 2, 1]
    assert repo.get_draft_version(uuid.UUID(session_id), 3)["draft"] == (
        repo.get_draft_version(uuid.UUID(session_id), 1)["draft"]
    )

    missing = client.get(f"{BASE}/sessions/{uuid.uuid4()}/draft-versions")
    assert missing.status_code == 404
    missing_restore = client.post(
        f"{BASE}/sessions/{session_id}/draft-versions/99/restore"
    )
    assert missing_restore.status_code == 404
