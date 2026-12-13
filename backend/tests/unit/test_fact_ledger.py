"""事实账本（Fact Ledger）单元测试 —— 智能体能力优化 M2。

覆盖三层：
- ``backend.orchestration.fact_ledger``：归一化 + 写入判定（纯逻辑）
- ``backend.data.fact_ledger_repository``：SQLite 读写 + ``record`` 语义
- ``backend.api.orchestration_facts_router``：REST 端点契约
"""

from __future__ import annotations

import pytest

from backend.data import database as db_mod
from backend.data.fact_ledger_repository import FactLedgerRepository, new_fact_id
from backend.orchestration.fact_ledger import (
    DECISION_CONTEST,
    DECISION_CREATE,
    DECISION_IDEMPOTENT,
    DECISION_SUPERSEDE,
    STATUS_ACTIVE,
    STATUS_CONTESTED,
    STATUS_RETRACTED,
    STATUS_SUPERSEDED,
    make_fact,
    normalize_fact,
)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    """建一个新的 tmp DB（触发 v28 迁移）。"""
    db_path = tmp_path / "fact_ledger_test.db"
    monkeypatch.setenv("SAGE_DB_PATH", str(db_path))
    monkeypatch.setattr(db_mod, "_db", None)
    database = db_mod.get_database()
    database.init_db()
    return database


def _verb_for(predicate: str) -> str:
    return {
        "uses": "使用",
        "is": "是",
        "value": "的值为",
    }.get(predicate, "使用")


def _fact(
    scope="s1",
    subject="项目",
    predicate="uses",
    value="FastAPI",
    source="scout",
    confidence=1.0,
    now_ms=1000,
):
    normalized = normalize_fact(f"{subject}{_verb_for(predicate)}{value}", source)
    assert normalized is not None
    return make_fact(
        scope=scope,
        normalized=normalized,
        fact_id=new_fact_id(),
        confidence=confidence,
        now_ms=now_ms,
    )


class TestNormalizeFact:
    def test_key_value_form(self):
        got = normalize_fact("Python版本: 3.10", "scout")
        assert got is not None
        assert got.subject == "Python版本"
        assert got.predicate == "value"
        assert got.value == "3.10"
        assert got.source == "scout"

    def test_subject_verb_value_form(self):
        got = normalize_fact("项目使用 FastAPI")
        assert got is not None
        assert got.subject == "项目"
        assert got.predicate == "uses"
        assert got.value == "FastAPI"

    def test_unparsable_returns_none(self):
        assert normalize_fact("今天天气不错") is None
        assert normalize_fact("") is None
        assert normalize_fact("   ") is None

    def test_bullet_prefix_stripped(self):
        got = normalize_fact("- 项目使用 FastAPI")
        assert got is not None
        assert got.subject == "项目"

    def test_oversize_value_rejected(self):
        assert normalize_fact("项目使用 " + "x" * 600) is None

    def test_english_verb_requires_word_boundary(self):
        got = normalize_fact("this is FastAPI")
        assert got is not None
        # "is" 命中但 "this" 应留在主语侧
        assert got.subject == "this"
        assert got.value == "FastAPI"


class TestFactLedgerRepository:
    def test_insert_and_get(self, db):
        repo = FactLedgerRepository()
        fact = _fact()
        repo.insert(fact)
        got = repo.get(fact.fact_id)
        assert got is not None
        assert got.subject == "项目"
        assert got.value == "FastAPI"
        assert got.status == STATUS_ACTIVE

    def test_get_missing_returns_none(self, db):
        assert FactLedgerRepository().get("fact-nope") is None

    def test_same_millisecond_insert_retries_with_bumped_valid_from(self, db):
        repo = FactLedgerRepository()
        first = _fact(now_ms=5000)
        second = _fact(now_ms=5000)
        repo.insert(first)
        repo.insert(second)
        assert repo.get(second.fact_id).valid_from == 5001

    def test_record_create_when_no_active(self, db):
        repo = FactLedgerRepository()
        decision, stored = repo.record(_fact(now_ms=1000))
        assert decision.kind == DECISION_CREATE
        assert stored.status == STATUS_ACTIVE

    def test_record_idempotent_same_value(self, db):
        repo = FactLedgerRepository()
        first = _fact(now_ms=1000)
        repo.record(first)
        second = _fact(now_ms=2000)
        decision, stored = repo.record(second)
        assert decision.kind == DECISION_IDEMPOTENT
        assert stored.fact_id == first.fact_id

    def test_record_supersede_different_value_same_source(self, db):
        repo = FactLedgerRepository()
        first = _fact(value="FastAPI", now_ms=1000)
        repo.record(first)
        second = _fact(value="Django", now_ms=2000)
        decision, stored = repo.record(second)
        assert decision.kind == DECISION_SUPERSEDE
        assert stored.status == STATUS_ACTIVE
        old = repo.get(first.fact_id)
        assert old.status == STATUS_SUPERSEDED
        assert old.superseded_by == second.fact_id
        assert old.valid_to == 2000

    def test_record_contest_on_source_conflict_with_similar_confidence(self, db):
        repo = FactLedgerRepository()
        first = _fact(value="FastAPI", source="scout-a", confidence=0.9, now_ms=1000)
        repo.record(first)
        second = _fact(value="Django", source="scout-b", confidence=0.85, now_ms=2000)
        decision, stored = repo.record(second)
        assert decision.kind == DECISION_CONTEST
        assert stored.status == STATUS_CONTESTED
        assert repo.get(first.fact_id).status == STATUS_CONTESTED

    def test_record_supersede_when_confidence_gap_large(self, db):
        repo = FactLedgerRepository()
        first = _fact(value="FastAPI", source="scout-a", confidence=0.5, now_ms=1000)
        repo.record(first)
        second = _fact(value="Django", source="scout-b", confidence=0.95, now_ms=2000)
        decision, _stored = repo.record(second)
        assert decision.kind == DECISION_SUPERSEDE

    def test_find_active_excludes_non_active(self, db):
        repo = FactLedgerRepository()
        first = _fact(now_ms=1000)
        repo.record(first)
        repo.retract(first.fact_id, 1500)
        assert repo.find_active("s1", "项目", "uses") == []

    def test_list_facts_filters_and_paginates(self, db):
        repo = FactLedgerRepository()
        for idx in range(3):
            repo.record(_fact(value=f"v{idx}", now_ms=1000 + idx))
        items, total = repo.list_facts(scope="s1", limit=2, offset=0)
        assert total == 3
        assert len(items) == 2
        items, total = repo.list_facts(scope="other")
        assert total == 0
        assert items == []

    def test_stats_counts_by_status(self, db):
        repo = FactLedgerRepository()
        first = _fact(value="FastAPI", now_ms=1000)
        repo.record(first)
        second = _fact(value="Django", now_ms=2000)
        repo.record(second)
        # 软失效当前 active 的那条 —— 旧事实保持 superseded
        repo.retract(second.fact_id, 2500)
        counts = repo.stats(scope="s1")
        assert counts["total"] == 2
        assert counts["retracted"] == 1
        assert counts["superseded"] == 1
        assert counts["active"] == 0

    def test_retract_sets_valid_to(self, db):
        repo = FactLedgerRepository()
        fact = _fact(now_ms=1000)
        repo.record(fact)
        repo.retract(fact.fact_id, 9999)
        got = repo.get(fact.fact_id)
        assert got.status == STATUS_RETRACTED
        assert got.valid_to == 9999


class TestFactsRouter:
    def _client(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from backend.api.orchestration_facts_router import router

        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        return TestClient(app)

    def test_list_empty(self, db):
        resp = self._client().get("/api/v1/orchestration/facts")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 0
        assert body["items"] == []

    def test_ingest_then_list(self, db):
        client = self._client()
        resp = client.post(
            "/api/v1/orchestration/facts",
            json={"scope": "s1", "text": "Python版本: 3.10", "source": "scout"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["decision"] == "create"
        assert body["fact"]["value"] == "3.10"

        listed = client.get("/api/v1/orchestration/facts").json()
        assert listed["total"] == 1
        assert listed["items"][0]["subject"] == "Python版本"

    def test_ingest_unparsable_returns_422(self, db):
        resp = self._client().post(
            "/api/v1/orchestration/facts",
            json={"scope": "s1", "text": "今天天气不错"},
        )
        assert resp.status_code == 422

    def test_stats_endpoint_not_swallowed_by_fact_id(self, db):
        client = self._client()
        client.post(
            "/api/v1/orchestration/facts",
            json={"scope": "s1", "text": "Python版本: 3.10"},
        )
        resp = client.get("/api/v1/orchestration/facts/stats")
        assert resp.status_code == 200
        assert resp.json()["total"] == 1
        assert resp.json()["active"] == 1

    def test_get_detail_and_404(self, db):
        client = self._client()
        created = client.post(
            "/api/v1/orchestration/facts",
            json={"scope": "s1", "text": "Python版本: 3.10"},
        ).json()
        fact_id = created["fact"]["fact_id"]
        assert client.get(f"/api/v1/orchestration/facts/{fact_id}").status_code == 200
        assert client.get("/api/v1/orchestration/facts/fact-missing").status_code == 404

    def test_delete_soft_retracts(self, db):
        client = self._client()
        created = client.post(
            "/api/v1/orchestration/facts",
            json={"scope": "s1", "text": "Python版本: 3.10"},
        ).json()
        fact_id = created["fact"]["fact_id"]
        resp = client.delete(f"/api/v1/orchestration/facts/{fact_id}")
        assert resp.status_code == 200
        assert resp.json()["status"] == STATUS_RETRACTED

    def test_invalid_status_filter_returns_422(self, db):
        resp = self._client().get("/api/v1/orchestration/facts?status=bogus")
        assert resp.status_code == 422
