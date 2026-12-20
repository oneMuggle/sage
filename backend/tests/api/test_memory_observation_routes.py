"""观察层路由测试：GET /memory/observations 列表 + 详情（来源解析/演进史）。"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend.api import legacy_memory_observation_routes as routes
from backend.memory.observation import ObservationStore


class _FakeStore:
    def __init__(self, db, rows=None) -> None:
        self.db = db
        self.rows = rows or {}

    def get_by_id(self, mid):
        return self.rows.get(mid)


class _FakeMM:
    def __init__(self, db, episodic_rows=None, semantic_rows=None) -> None:
        self.episodic = _FakeStore(db, episodic_rows)
        self.semantic = _FakeStore(db, semantic_rows)


def _seed(db):
    store = ObservationStore(db)
    oid = store.create(
        "用户偏好用 ruff 做代码格式化",
        scope="user",
        source_memory_ids=["e1", "s1", "missing-1"],
        now_ms=1_800_000_000_000,
    )
    store.refine(
        oid,
        "用户偏好用 ruff 做代码格式化并保留中文注释",
        source_memory_ids=["e2"],
        now_ms=1_800_000_001_000,
    )
    store.attach_evidence(oid, ["e3"], now_ms=1_800_000_002_000)  # 新证据 → stale
    other = store.create(
        "项目约定一律走 alembic",
        source_memory_ids=["e1"],
        now_ms=1_800_000_003_000,
    )
    dead = store.create("旧观察", source_memory_ids=["e9"], now_ms=1_800_000_004_000)
    store.invalidate(dead)
    return oid, other


def test_list_observations_paginated_and_stale(monkeypatch, setup_test_db) -> None:
    db = setup_test_db
    oid, other = _seed(db)
    monkeypatch.setattr(routes, "get_memory_manager", lambda: _FakeMM(db))

    result = routes.list_observations(page=1, page_size=20)

    assert result["total"] == 2
    ids = [it["id"] for it in result["items"]]
    assert set(ids) == {oid, other}
    by_id = {it["id"]: it for it in result["items"]}
    # 有 newer evidence 未整合 → stale=True；proof 含 refine/attach 后并集（3+1+1）
    assert by_id[oid]["stale"] is True
    assert by_id[oid]["proof_count"] == 5
    assert by_id[other]["stale"] is False
    # 分页：page_size=1 只回一条
    page1 = routes.list_observations(page=1, page_size=1)
    assert len(page1["items"]) == 1
    assert page1["total"] == 2
    # 超上限 clamp
    clamped = routes.list_observations(page=1, page_size=9999)
    assert clamped["page_size"] == 100


def test_list_observations_empty_when_store_unavailable(monkeypatch) -> None:
    def _boom():
        raise RuntimeError("manager 未装配")

    monkeypatch.setattr(routes, "get_memory_manager", _boom)
    result = routes.list_observations(page=1, page_size=20)
    assert result == {"items": [], "total": 0, "page": 1, "page_size": 20}


def test_observation_detail_resolves_sources_and_history(
    monkeypatch, setup_test_db
) -> None:
    db = setup_test_db
    oid, _other = _seed(db)
    mm = _FakeMM(
        db,
        episodic_rows={
            "e1": {"content": "用户偏好用 ruff", "title": "偏好", "importance": 6,
                   "created_at": 1000, "invalid_at": None},
            "e2": {"content": "要求中文注释", "title": "注释", "importance": 5,
                   "created_at": 2000, "invalid_at": None},
            "e3": {"content": "再确认一次", "title": "确认", "importance": 5,
                   "created_at": 3000, "invalid_at": None},
        },
        semantic_rows={
            "s1": {"content": "ruff 是 Python linter", "title": "ruff",
                   "created_at": 1500, "invalid_at": None},
        },
    )
    monkeypatch.setattr(routes, "get_memory_manager", lambda: mm)

    detail = routes.get_observation_detail(oid)

    obs = detail["observation"]
    assert obs["id"] == oid
    assert obs["stale"] is True
    sources = {s["id"]: s for s in detail["sources"]}
    assert sources["e1"]["layer"] == "episodic"
    assert sources["e1"]["content"] == "用户偏好用 ruff"
    assert sources["s1"]["layer"] == "semantic"
    assert sources["missing-1"]["missing"] is True
    # 演进史：refine 前的旧文本
    assert detail["history"]
    assert detail["history"][0]["content"] == "用户偏好用 ruff 做代码格式化"


def test_observation_detail_404_and_503(monkeypatch, setup_test_db) -> None:
    db = setup_test_db
    monkeypatch.setattr(routes, "get_memory_manager", lambda: _FakeMM(db))
    with pytest.raises(HTTPException) as excinfo:
        routes.get_observation_detail("no-such-observation")
    assert excinfo.value.status_code == 404

    def _boom():
        raise RuntimeError("down")

    monkeypatch.setattr(routes, "get_memory_manager", _boom)
    with pytest.raises(HTTPException) as excinfo2:
        routes.get_observation_detail("whatever")
    assert excinfo2.value.status_code == 503
