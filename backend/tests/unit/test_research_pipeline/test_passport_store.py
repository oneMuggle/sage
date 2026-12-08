"""reset-boundary 账本 SQLite 仓储与内存实现单测（T3）。

覆盖：schema 幂等 / 边界追加链式哈希 / 持久化 / 空库收养护照账本 /
本地前缀匹配只追加 resume / 分叉拒绝 / 双续接拒绝 / 篡改拒绝 / 内存实现。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from backend.data.database import Database
from backend.research_pipeline.passport_ledger import LedgerError, append_boundary_entry
from backend.research_pipeline.passport_store import (
    MemoryResetBoundaryStore,
    ResetBoundaryRepository,
    SqliteResetBoundaryStore,
)

ENTRY1_FIELDS = {
    "project_id": "p1",
    "stage": "literature",
    "next": "planning",
    "snapshot_digest": "a" * 64,
    "generated_at": "2026-12-08T00:00:00+00:00",
    "session_marker": "0123456789abcdef",
}

ENTRY2_FIELDS = {
    "project_id": "p1",
    "stage": "writing",
    "next": None,
    "snapshot_digest": "b" * 64,
    "generated_at": "2026-12-08T01:00:00+00:00",
    "session_marker": "fedcba9876543210",
}

HASH1 = "2a82ab979224"
HASH2 = "668b13a0013c"


def _resume_fields(boundary_hash=HASH1, **overrides):
    fields = {
        "project_id": "p1",
        "consumes_hash": boundary_hash,
        "stage": "literature",
        "generated_at": "2026-12-08T02:00:00+00:00",
        "session_marker": "1111222233334444",
        "user_note": None,
    }
    fields.update(overrides)
    return fields


def _seed_two_boundaries():
    ledger = append_boundary_entry((), dict(ENTRY1_FIELDS))
    return append_boundary_entry(ledger, dict(ENTRY2_FIELDS))


@pytest.fixture()
def db():
    with tempfile.TemporaryDirectory() as tmpdir:
        database = Database(str(Path(tmpdir) / "passport.db"))
        database.init_db()
        try:
            yield database
        finally:
            database.close()


@pytest.fixture()
def repo(db):
    repository = ResetBoundaryRepository(db)
    repository.ensure_schema()
    return repository


class TestRepository:
    def test_ensure_schema_idempotent(self, repo):
        repo.ensure_schema()
        repo.ensure_schema()

    def test_append_boundary_chains_hashes(self, repo):
        first, seq1 = repo.append_boundary("p1", dict(ENTRY1_FIELDS))
        second, seq2 = repo.append_boundary("p1", dict(ENTRY2_FIELDS))
        assert first["hash"] == HASH1
        assert second["hash"] == HASH2
        assert (seq1, seq2) == (0, 1)

    def test_entries_persist_and_ordered(self, db, repo):
        repo.append_boundary("p1", dict(ENTRY1_FIELDS))
        repo.append_boundary("p1", dict(ENTRY2_FIELDS))
        fresh = ResetBoundaryRepository(db)
        entries = fresh.list_entries("p1")
        assert [e["hash"] for e in entries] == [HASH1, HASH2]
        assert fresh.list_entries("other") == []

    def test_consume_adopts_seed_when_local_empty(self, repo):
        seed = _seed_two_boundaries()
        entry, seq = repo.consume(
            "p1",
            seed,
            HASH1,
            _resume_fields(HASH1, user_note="恢复"),
        )
        assert entry["kind"] == "resume"
        assert entry["consumes_hash"] == HASH1
        assert entry["user_note"] == "恢复"
        assert seq == 2
        entries = repo.list_entries("p1")
        assert len(entries) == 3
        assert [e["kind"] for e in entries] == ["boundary", "boundary", "resume"]

    def test_consume_accepts_matching_prefix(self, repo):
        repo.append_boundary("p1", dict(ENTRY1_FIELDS))
        repo.append_boundary("p1", dict(ENTRY2_FIELDS))
        seed = _seed_two_boundaries()[:1]  # 本地历史更长的合法前缀
        entry, seq = repo.consume("p1", seed, HASH1, _resume_fields(HASH1))
        assert entry["kind"] == "resume"
        assert seq == 2
        entries = repo.list_entries("p1")
        assert len(entries) == 3
        assert [e["kind"] for e in entries] == ["boundary", "boundary", "resume"]

    def test_consume_rejects_divergent_ledger(self, repo):
        repo.append_boundary("p1", dict(ENTRY1_FIELDS))
        divergent = list(_seed_two_boundaries())
        divergent[0] = dict(divergent[0], snapshot_digest="c" * 64)
        with pytest.raises(LedgerError):
            repo.consume("p1", divergent, HASH1, _resume_fields(HASH1))

    def test_consume_rejects_seed_longer_than_local(self, repo):
        repo.append_boundary("p1", dict(ENTRY1_FIELDS))
        seed = _seed_two_boundaries()
        with pytest.raises(LedgerError):
            repo.consume("p1", seed, HASH1, _resume_fields(HASH1))

    def test_double_consume_rejected(self, repo):
        seed = _seed_two_boundaries()
        repo.consume("p1", seed, HASH1, _resume_fields(HASH1))
        with pytest.raises(LedgerError):
            repo.consume("p1", seed, HASH1, _resume_fields(HASH1))

    def test_unknown_boundary_rejected(self, repo):
        seed = _seed_two_boundaries()
        with pytest.raises(LedgerError):
            repo.consume("p1", seed, "ffffffffffff", _resume_fields("ffffffffffff"))

    def test_tampered_seed_rejected(self, repo):
        seed = list(_seed_two_boundaries())
        seed[0] = dict(seed[0], snapshot_digest="c" * 64)
        with pytest.raises(LedgerError):
            repo.consume("p1", seed, HASH1, _resume_fields(HASH1))

    def test_empty_seed_rejected(self, repo):
        with pytest.raises(LedgerError):
            repo.consume("p1", [], HASH1, _resume_fields(HASH1))


class TestSqliteStoreFacade:
    async def test_async_roundtrip(self, repo):
        store = SqliteResetBoundaryStore(repo)
        entry, seq = await store.append_boundary("p1", dict(ENTRY1_FIELDS))
        assert entry["hash"] == HASH1
        assert seq == 0
        seed = await store.list_entries("p1")
        resume, resume_seq = await store.consume(
            "p1", seed, HASH1, _resume_fields(HASH1)
        )
        assert resume["kind"] == "resume"
        assert resume_seq == 1


class TestMemoryStore:
    async def test_append_and_consume(self):
        store = MemoryResetBoundaryStore()
        entry, seq = await store.append_boundary("p1", dict(ENTRY1_FIELDS))
        assert entry["hash"] == HASH1
        assert seq == 0
        seed = await store.list_entries("p1")
        resume, resume_seq = await store.consume(
            "p1", seed, HASH1, _resume_fields(HASH1)
        )
        assert resume["consumes_hash"] == HASH1
        assert resume_seq == 1

    async def test_double_consume_rejected(self):
        store = MemoryResetBoundaryStore()
        seed = _seed_two_boundaries()
        await store.consume("p1", seed, HASH1, _resume_fields(HASH1))
        with pytest.raises(LedgerError):
            await store.consume("p1", seed, HASH1, _resume_fields(HASH1))

    async def test_projects_isolated(self):
        store = MemoryResetBoundaryStore()
        await store.append_boundary("p1", dict(ENTRY1_FIELDS))
        assert await store.list_entries("p2") == []
