"""规划大纲持久化：normalize / 内存与 SQLite 仓储 / REST 端点测试。"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.data.database import Database
from backend.research_pipeline.outline_store import (
    MAX_OUTLINE_ITEMS,
    MemoryPlanningOutlineStore,
    PlanningOutlineRepository,
    normalize_outline_items,
)
from backend.research_pipeline.router import create_research_pipeline_router

pytestmark = pytest.mark.unit

BASE = "/api/v1/research-pipeline"


def test_normalize_outline_items_valid():
    items = normalize_outline_items(
        [
            {"id": "a", "title": " 引言 ", "level": 1},
            {"title": "背景", "level": 2},
            {"id": "a", "title": "重复 id 被忽略", "level": 1},
        ]
    )
    assert len(items) == 2
    assert items[0] == {"id": "a", "title": "引言", "level": 1}
    assert items[1]["title"] == "背景"
    assert items[1]["level"] == 2
    assert items[1]["id"]  # 缺 id 自动生成
    assert normalize_outline_items([]) == []


def test_normalize_outline_items_rejects_invalid():
    with pytest.raises(ValueError, match="数组"):
        normalize_outline_items("not-a-list")
    with pytest.raises(ValueError, match="过多"):
        normalize_outline_items(
            [{"title": "节", "level": 1} for _ in range(MAX_OUTLINE_ITEMS + 1)]
        )
    with pytest.raises(ValueError, match="对象"):
        normalize_outline_items(["bad"])
    with pytest.raises(ValueError, match="title 不能为空"):
        normalize_outline_items([{"title": "  ", "level": 1}])
    with pytest.raises(ValueError, match="title 过长"):
        normalize_outline_items([{"title": "长" * 201, "level": 1}])
    with pytest.raises(ValueError, match="level"):
        normalize_outline_items([{"title": "节", "level": 4}])
    with pytest.raises(ValueError, match="level"):
        normalize_outline_items([{"title": "节", "level": True}])
    with pytest.raises(ValueError, match="id 必须是字符串"):
        normalize_outline_items([{"id": 123, "title": "节", "level": 1}])
    with pytest.raises(ValueError, match="id 过长"):
        normalize_outline_items([{"id": "x" * 129, "title": "节", "level": 1}])
    # 空白 id 视为缺失，自动生成
    generated = normalize_outline_items([{"id": "  ", "title": "节", "level": 1}])
    assert generated[0]["id"]


def test_memory_store_roundtrip_and_isolation():
    store = MemoryPlanningOutlineStore()
    assert store.get("p1") is None
    items = [{"id": "a", "title": "引言", "level": 1}]
    updated_at = store.save("p1", items)
    assert updated_at
    record = store.get("p1")
    assert record == {"items": items, "updated_at": updated_at}
    # 返回副本：外部修改不影响存储
    record["items"].append({"id": "b", "title": "x", "level": 1})
    assert len(store.get("p1")["items"]) == 1


@pytest.fixture()
def db():
    with tempfile.TemporaryDirectory() as tmpdir:
        database = Database(str(Path(tmpdir) / "outline.db"))
        database.init_db()
        try:
            yield database
        finally:
            database.close()


def test_sqlite_repository_roundtrip_and_persistence(db):
    repo = PlanningOutlineRepository(db)
    repo.ensure_schema()
    repo.ensure_schema()  # 幂等
    assert repo.get("p1") is None

    items = [{"id": "a", "title": "引言", "level": 1}]
    updated_at = repo.save("p1", items)
    record = repo.get("p1")
    assert record["items"] == items
    assert record["updated_at"] == updated_at

    # 覆盖保存
    new_items = [
        {"id": "a", "title": "引言", "level": 1},
        {"id": "b", "title": "方法", "level": 2},
    ]
    repo.save("p1", new_items)
    assert repo.get("p1")["items"] == new_items

    # 新仓储实例（模拟重启）仍可读
    other = PlanningOutlineRepository(db)
    assert other.get("p1")["items"] == new_items
    assert other.get("other") is None


def test_sqlite_repository_corrupt_json_reads_none(db):
    repo = PlanningOutlineRepository(db)
    repo.ensure_schema()
    conn = db.get_connection()
    rows = [
        ("bad-json", "{not json"),
        ("bad-shape", "[123]"),
        ("bad-item", '[{"id":"a"}]'),
        ("bad-level", '[{"id":"a","title":"节","level":true}]'),
    ]
    for project_id, payload in rows:
        conn.execute(
            "INSERT OR REPLACE INTO research_pipeline_outlines "
            "(project_id, outline_json, updated_at) VALUES (?, ?, ?)",
            (project_id, payload, "2026-12-18T00:00:00+00:00"),
        )
    conn.commit()
    for project_id, _payload in rows:
        assert repo.get(project_id) is None
    # 混合合法 + 损坏条目：保留合法条目
    conn.execute(
        "INSERT OR REPLACE INTO research_pipeline_outlines "
        "(project_id, outline_json, updated_at) VALUES (?, ?, ?)",
        (
            "mixed",
            '[123, {"id":"a","title":"引言","level":1}]',
            "2026-12-18T00:00:00+00:00",
        ),
    )
    conn.commit()
    assert repo.get("mixed")["items"] == [{"id": "a", "title": "引言", "level": 1}]


def _client(outline_store):
    app = FastAPI()
    app.include_router(
        create_research_pipeline_router(outline_store=outline_store)
    )
    return TestClient(app)


def test_planning_outline_get_put_roundtrip():
    store = MemoryPlanningOutlineStore()
    client = _client(store)

    resp = client.get(f"{BASE}/p1/planning-outline")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"project_id": "p1", "items": [], "updated_at": None}

    resp = client.put(
        f"{BASE}/p1/planning-outline",
        json={
            "items": [
                {"id": "a", "title": " 引言 ", "level": 1},
                {"title": "方法", "level": 2},
            ]
        },
    )
    assert resp.status_code == 200, resp.text
    saved = resp.json()
    assert saved["project_id"] == "p1"
    assert saved["items"][0] == {"id": "a", "title": "引言", "level": 1}
    assert saved["items"][1]["title"] == "方法"
    assert saved["items"][1]["id"]
    assert saved["updated_at"]

    fetched = client.get(f"{BASE}/p1/planning-outline").json()
    assert fetched == saved
    # 不同项目互不影响
    other = client.get(f"{BASE}/p2/planning-outline").json()
    assert other["items"] == []


def test_planning_outline_put_validation_errors():
    client = _client(MemoryPlanningOutlineStore())
    resp = client.put(
        f"{BASE}/p1/planning-outline",
        json={"items": [{"title": "节", "level": 9}]},
    )
    assert resp.status_code == 400
    assert "level" in resp.json()["detail"]
    resp = client.put(
        f"{BASE}/p1/planning-outline",
        json={"items": [{"title": " ", "level": 1}]},
    )
    assert resp.status_code == 400
    # 严格类型：bool / 数字字符串 / 浮点 level 不得被 DTO 宽松折算成 int
    for bad_level in (True, "1", 1.0):
        resp = client.put(
            f"{BASE}/p1/planning-outline",
            json={"items": [{"title": "节", "level": bad_level}]},
        )
        assert resp.status_code == 400, (bad_level, resp.text)
        assert "level" in resp.json()["detail"]
    # 缺 title / 非对象条目 → 语义校验 400
    assert (
        client.put(
            f"{BASE}/p1/planning-outline", json={"items": [{"level": 1}]}
        ).status_code
        == 400
    )
    assert (
        client.put(
            f"{BASE}/p1/planning-outline", json={"items": ["bad"]}
        ).status_code
        == 400
    )
    too_many = [{"title": "节", "level": 1} for _ in range(MAX_OUTLINE_ITEMS + 1)]
    resp = client.put(f"{BASE}/p1/planning-outline", json={"items": too_many})
    assert resp.status_code == 400
    # 顶层结构缺失（items 非数组 / 缺失）由 Pydantic 校验 → 422
    assert (
        client.put(f"{BASE}/p1/planning-outline", json={"items": "bad"}).status_code
        == 422
    )
    assert client.put(f"{BASE}/p1/planning-outline", json={}).status_code == 422


def test_planning_outline_sqlite_store_roundtrip(db):
    repo = PlanningOutlineRepository(db)
    repo.ensure_schema()
    client = _client(repo)
    resp = client.put(
        f"{BASE}/p1/planning-outline",
        json={"items": [{"id": "a", "title": "引言", "level": 1}]},
    )
    assert resp.status_code == 200, resp.text
    fetched = client.get(f"{BASE}/p1/planning-outline").json()
    assert fetched["items"] == [{"id": "a", "title": "引言", "level": 1}]
