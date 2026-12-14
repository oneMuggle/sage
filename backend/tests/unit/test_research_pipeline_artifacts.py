"""阶段产物链（handoff 合同 + artifact 仓储 + 路由）测试。"""

from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.data.database import Database
from backend.research_pipeline.artifacts import (
    MemoryArtifactStore,
    PipelineArtifactRepository,
    SqliteArtifactStore,
    passport_corpus,
    passport_paper_keys,
    passport_root,
)
from backend.research_pipeline.handoff import HANDOFF_KINDS, validate_stage_kind
from backend.research_pipeline.router import (
    StateStore,
    create_research_pipeline_router,
)


def test_handoff_validates_stage_kind():
    assert validate_stage_kind("ideation", "rq_brief").value == "ideation"
    assert validate_stage_kind("literature", "passport").value == "literature"
    with pytest.raises(ValueError, match="不允许产物"):
        validate_stage_kind("ideation", "passport")
    with pytest.raises(ValueError, match="未知流水线阶段"):
        validate_stage_kind("nope", "rq_brief")


def test_handoff_kinds_cover_all_stages():
    from backend.research_pipeline.models import PIPELINE_STAGE_ORDER

    assert set(HANDOFF_KINDS) == set(PIPELINE_STAGE_ORDER)
    assert all(kinds for kinds in HANDOFF_KINDS.values())


@pytest.fixture()
def db():
    with tempfile.TemporaryDirectory() as tmpdir:
        database = Database(str(Path(tmpdir) / "artifacts.db"))
        database.init_db()
        try:
            yield database
        finally:
            database.close()


@pytest.fixture()
def repo(db):
    repository = PipelineArtifactRepository(db)
    repository.ensure_schema()
    return repository


def test_repository_roundtrip_and_filter(repo):
    first = repo.record(
        "p1", "literature", "literature_run", path="run-1",
        metadata={"papers": 5},
    )
    second = repo.record(
        "p1", "literature", "passport", path="/ws/export/passport.zip",
        sha256="abc123", metadata={"papers": 5, "evidence": 3},
    )
    repo.record("p2", "ideation", "rq_brief", metadata={"q": "T"})

    all_rows = repo.list("p1")
    assert {row.id for row in all_rows} == {first.id, second.id}
    assert all_rows[0].created_at  # 倒序最新在前

    lit_rows = repo.list("p1", stage="literature")
    assert len(lit_rows) == 2
    assert repo.list("p1", stage="review") == []

    passport = repo.list("p1", stage="literature")[0]
    assert passport.metadata["evidence"] == 3
    assert passport.sha256 == "abc123"


def test_repository_persists_across_instances(tmp_path):
    path = str(tmp_path / "persist.db")
    db1 = Database(path)
    db1.init_db()
    try:
        repo1 = PipelineArtifactRepository(db1)
        repo1.ensure_schema()
        repo1.record("p1", "ideation", "rq_brief", metadata={"q": "T"})
    finally:
        db1.close()

    db2 = Database(path)
    db2.init_db()
    try:
        repo2 = PipelineArtifactRepository(db2)
        repo2.ensure_schema()
        rows = repo2.list("p1")
        assert len(rows) == 1
        assert rows[0].metadata == {"q": "T"}
    finally:
        db2.close()


@pytest.fixture()
def client():
    app = FastAPI()
    app.include_router(
        create_research_pipeline_router(
            store=StateStore(),
            artifact_store=MemoryArtifactStore(),
        )
    )
    return TestClient(app)


def _init_project(client: TestClient, project_id: str = "p1") -> None:
    resp = client.post(
        "/api/v1/research-pipeline/init", json={"project_id": project_id}
    )
    assert resp.status_code == 200, resp.text


def test_router_record_and_list(client):
    _init_project(client)
    resp = client.post(
        "/api/v1/research-pipeline/p1/artifacts",
        json={
            "stage": "literature",
            "kind": "passport",
            "path": "/ws/.sage/literature_runs/r1/export/passport",
            "sha256": "deadbeef",
            "metadata": {"papers": 5},
        },
    )
    assert resp.status_code == 200, resp.text
    created = resp.json()
    assert created["stage"] == "literature"
    assert created["kind"] == "passport"
    assert created["metadata"] == {"papers": 5}

    client.post(
        "/api/v1/research-pipeline/p1/artifacts",
        json={"stage": "ideation", "kind": "rq_brief", "metadata": {"q": "T"}},
    )

    listed = client.get("/api/v1/research-pipeline/p1/artifacts").json()
    assert len(listed["artifacts"]) == 2

    filtered = client.get(
        "/api/v1/research-pipeline/p1/artifacts", params={"stage": "literature"}
    ).json()
    assert len(filtered["artifacts"]) == 1
    assert filtered["artifacts"][0]["kind"] == "passport"


def test_router_rejects_cross_stage_kind(client):
    _init_project(client)
    resp = client.post(
        "/api/v1/research-pipeline/p1/artifacts",
        json={"stage": "ideation", "kind": "passport"},
    )
    assert resp.status_code == 400
    assert "不允许产物" in resp.json()["detail"]


def test_router_rejects_unknown_stage_filter(client):
    _init_project(client)
    resp = client.get(
        "/api/v1/research-pipeline/p1/artifacts", params={"stage": "nope"}
    )
    assert resp.status_code == 400


def test_router_unknown_project_returns_404(client):
    resp = client.post(
        "/api/v1/research-pipeline/missing/artifacts",
        json={"stage": "ideation", "kind": "rq_brief"},
    )
    assert resp.status_code == 404
    resp = client.get("/api/v1/research-pipeline/missing/artifacts")
    assert resp.status_code == 404


class _BrokenStore:
    async def list(self, project_id, stage=None):
        raise RuntimeError("db down")


def test_passport_root_fails_open_when_list_raises():
    assert asyncio.run(passport_root(_BrokenStore(), "p1")) is None


def test_passport_paper_keys_none_without_passport():
    assert asyncio.run(passport_paper_keys(MemoryArtifactStore(), "p1")) is None


def test_passport_paper_keys_reads_known_keys(tmp_path):
    passport_dir = tmp_path / "passport"
    passport_dir.mkdir()
    (passport_dir / "papers.jsonl").write_text(
        json.dumps({"paper_key": "p1"})
        + "\n"
        + json.dumps({"title": "no key"})
        + "\n",
        encoding="utf-8",
    )
    store = MemoryArtifactStore()
    asyncio.run(store.record("p1", "literature", "passport", path=str(passport_dir)))

    assert asyncio.run(passport_paper_keys(store, "p1")) == ["p1"]


def test_passport_paper_keys_fails_open_on_corrupt_papers(tmp_path):
    passport_dir = tmp_path / "passport"
    passport_dir.mkdir()
    (passport_dir / "papers.jsonl").write_text("{not json\n", encoding="utf-8")
    store = MemoryArtifactStore()
    asyncio.run(store.record("p1", "literature", "passport", path=str(passport_dir)))

    assert asyncio.run(passport_paper_keys(store, "p1")) is None


def test_passport_corpus_without_passport_returns_empty():
    assert asyncio.run(passport_corpus(MemoryArtifactStore(), "p1")) == ([], [])


def test_passport_corpus_fails_open_on_corrupt_papers(tmp_path):
    passport_dir = tmp_path / "passport"
    passport_dir.mkdir()
    (passport_dir / "papers.jsonl").write_text("{not json\n", encoding="utf-8")
    store = MemoryArtifactStore()
    asyncio.run(store.record("p1", "literature", "passport", path=str(passport_dir)))

    assert asyncio.run(passport_corpus(store, "p1")) == ([], [])


def test_passport_corpus_ignores_corrupt_claims(tmp_path):
    passport_dir = tmp_path / "passport"
    passport_dir.mkdir()
    (passport_dir / "papers.jsonl").write_text(
        json.dumps({"paper_key": "p1"}) + "\n", encoding="utf-8"
    )
    (passport_dir / "claims.jsonl").write_text("{not json\n", encoding="utf-8")
    store = MemoryArtifactStore()
    asyncio.run(store.record("p1", "literature", "passport", path=str(passport_dir)))

    papers, claims = asyncio.run(passport_corpus(store, "p1"))
    assert papers == [{"paper_key": "p1"}]
    assert claims == []


def test_repository_transaction_requires_idle_connection(repo, db):
    conn = db.get_connection()
    conn.execute("BEGIN")
    try:
        with pytest.raises(RuntimeError, match="idle database connection"):
            repo.record("p1", "ideation", "rq_brief")
    finally:
        conn.rollback()


def _insert_artifact_then_fail(conn) -> None:
    conn.execute(
        """INSERT INTO research_pipeline_artifacts
           (id, project_id, stage, kind, metadata_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            "x1",
            "p1",
            "ideation",
            "rq_brief",
            "{}",
            "2026-01-01T00:00:00+00:00",
        ),
    )
    raise RuntimeError("boom")


def test_repository_transaction_rolls_back_on_error(repo, db):
    with pytest.raises(RuntimeError, match="boom"), repo._transaction() as conn:
        _insert_artifact_then_fail(conn)

    assert repo.list("p1") == []
    assert db.get_connection().in_transaction is False


def test_list_tolerates_corrupt_metadata(repo, db):
    conn = db.get_connection()
    insert = (
        "INSERT INTO research_pipeline_artifacts "
        "(id, project_id, stage, kind, metadata_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)"
    )
    conn.execute(
        insert,
        (
            "bad",
            "p1",
            "ideation",
            "rq_brief",
            "{not json",
            "2026-01-01T00:00:00+00:00",
        ),
    )
    conn.execute(
        insert,
        (
            "non_dict",
            "p1",
            "ideation",
            "rq_brief",
            '"text"',
            "2026-01-02T00:00:00+00:00",
        ),
    )
    conn.commit()

    rows = repo.list("p1")
    assert {row.id: row.metadata for row in rows} == {
        "bad": {},
        "non_dict": {},
    }


def test_sqlite_artifact_store_async_facade(repo):
    store = SqliteArtifactStore(repo)
    record = asyncio.run(
        store.record(
            "p1", "literature", "passport", path="/ws/passport.zip", sha256="abc"
        )
    )
    assert asyncio.run(store.list("p1")) == [record]
    assert asyncio.run(store.list("p1", stage="review")) == []
