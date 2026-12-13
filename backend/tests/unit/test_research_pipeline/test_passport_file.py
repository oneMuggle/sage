"""passport 快照文件单测（T2）。

覆盖：快照构建 / 摘要确定性 / 写入-读取往返 / 5MB 上限 / 结构校验 /
账本链校验 / 产物核验三态（verified / stale / unverified）/ 路径段清洗。
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.research_pipeline.artifacts import ArtifactRecord
from backend.research_pipeline.models import (
    CheckpointRecord,
    CheckpointStatus,
    PipelineStage,
    PipelineState,
    PipelineStatus,
)
from backend.research_pipeline.passport import (
    PASSPORT_KERNEL,
    PASSPORT_MAX_BYTES,
    SNAPSHOT_SCHEMA_VERSION,
    PassportError,
    build_passport,
    build_pipeline_snapshot,
    load_passport,
    safe_project_segment,
    snapshot_digest,
    verify_artifacts,
    verify_snapshot_digest,
    write_passport,
)
from backend.research_pipeline.passport_ledger import append_boundary_entry


def _now():
    return datetime(2026, 12, 8, 3, 0, 0, tzinfo=timezone.utc)  # noqa: UP017


def _state(**overrides) -> PipelineState:
    checkpoint = CheckpointRecord(
        id="p1:writing:abcd1234",
        project_id="p1",
        stage=PipelineStage.WRITING,
        status=CheckpointStatus.CONFIRMED,
        created_at=_now(),
        confirmed_at=_now(),
        user_decision="continue",
        revision_round=0,
        note=None,
    )
    fields = {
        "project_id": "p1",
        "current_stage": PipelineStage.WRITING,
        "status": PipelineStatus.ACTIVE,
        "revision_round": 0,
        "checkpoints": (checkpoint,),
        "created_at": _now(),
        "updated_at": _now(),
    }
    fields.update(overrides)
    return PipelineState(**fields)


def _artifact(path=None, sha256=None, **overrides) -> ArtifactRecord:
    fields = {
        "id": "a1",
        "project_id": "p1",
        "stage": "writing",
        "kind": "draft",
        "path": path,
        "sha256": sha256,
        "metadata": {},
        "created_at": "2026-12-08T03:00:00+00:00",
    }
    fields.update(overrides)
    return ArtifactRecord(**fields)


def _boundary_fields(snapshot):
    return {
        "project_id": snapshot["project_id"],
        "stage": snapshot["current_stage"],
        "next": "pre_integrity",
        "snapshot_digest": snapshot_digest(snapshot),
        "generated_at": "2026-12-08T03:00:00+00:00",
        "session_marker": "0123456789abcdef",
    }


def _make_passport(artifacts=None):
    snapshot = build_pipeline_snapshot(_state(), artifacts or [])
    ledger = append_boundary_entry((), _boundary_fields(snapshot))
    passport = build_passport(
        snapshot=snapshot,
        ledger_entries=ledger,
        generated_at="2026-12-08T03:00:00+00:00",
    )
    return passport, ledger[-1]["hash"]


class TestSnapshot:
    def test_snapshot_fields(self):
        snapshot = build_pipeline_snapshot(_state(), [_artifact()])
        assert snapshot["project_id"] == "p1"
        assert snapshot["current_stage"] == "writing"
        assert snapshot["status"] == "active"
        assert snapshot["revision_round"] == 0
        assert snapshot["checkpoints"][0]["stage"] == "writing"
        assert snapshot["checkpoints"][0]["status"] == "confirmed"
        assert snapshot["artifacts"][0]["id"] == "a1"
        assert snapshot["created_at"].startswith("2026-12-08T03:00:00")

    def test_digest_is_deterministic_and_sensitive(self):
        snapshot = build_pipeline_snapshot(_state(), [])
        first = snapshot_digest(snapshot)
        assert first == snapshot_digest(build_pipeline_snapshot(_state(), []))
        assert len(first) == 64
        assert first != snapshot_digest(
            build_pipeline_snapshot(_state(revision_round=1), [])
        )


class TestPassportFile:
    def test_write_and_load_roundtrip(self, tmp_path: Path):
        passport, boundary_hash = _make_passport()
        path = write_passport(passport, tmp_path, boundary_hash)
        assert path.name == f"passport-{boundary_hash}.json"
        assert path.exists()
        loaded = load_passport(path)
        assert loaded["kernel"] == PASSPORT_KERNEL
        assert loaded["schema_version"] == SNAPSHOT_SCHEMA_VERSION
        assert loaded["project_id"] == "p1"
        assert loaded["snapshot"]["current_stage"] == "writing"
        assert loaded["reset_boundary"][0]["hash"] == boundary_hash

    def test_write_creates_parent_dirs(self, tmp_path: Path):
        passport, boundary_hash = _make_passport()
        target = tmp_path / "deep" / "nested"
        path = write_passport(passport, target, boundary_hash)
        assert path.exists()

    def test_load_rejects_oversized_file(self, tmp_path: Path):
        path = tmp_path / "big.json"
        path.write_bytes(b"x" * (PASSPORT_MAX_BYTES + 1))
        with pytest.raises(PassportError):
            load_passport(path)

    def test_load_rejects_bad_json(self, tmp_path: Path):
        path = tmp_path / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(PassportError):
            load_passport(path)

    def test_load_rejects_wrong_kernel(self, tmp_path: Path):
        passport, boundary_hash = _make_passport()
        passport["kernel"] = "other"
        path = write_passport(passport, tmp_path, boundary_hash)
        with pytest.raises(PassportError):
            load_passport(path)

    def test_load_rejects_missing_snapshot(self, tmp_path: Path):
        passport, boundary_hash = _make_passport()
        del passport["snapshot"]
        path = write_passport(passport, tmp_path, boundary_hash)
        with pytest.raises(PassportError):
            load_passport(path)

    def test_load_rejects_tampered_ledger(self, tmp_path: Path):
        passport, boundary_hash = _make_passport()
        passport["reset_boundary"][0]["stage"] = "planning"
        path = write_passport(passport, tmp_path, boundary_hash)
        with pytest.raises(PassportError) as excinfo:
            load_passport(path)
        assert "hash" in str(excinfo.value)

    def test_load_missing_file_raises(self, tmp_path: Path):
        with pytest.raises(PassportError):
            load_passport(tmp_path / "nope.json")


class TestSnapshotDigestBinding:
    def test_matching_digest_passes(self):
        passport, boundary_hash = _make_passport()
        entry = passport["reset_boundary"][0]
        assert verify_snapshot_digest(passport, entry) is True
        assert boundary_hash == entry["hash"]

    def test_tampered_snapshot_fails(self):
        passport, _ = _make_passport()
        entry = passport["reset_boundary"][0]
        passport["snapshot"]["revision_round"] = 9
        assert verify_snapshot_digest(passport, entry) is False


class TestVerifyArtifacts:
    def test_verified_when_hashes_match(self, tmp_path: Path):
        file_path = tmp_path / "draft.md"
        file_path.write_text("hello", encoding="utf-8")
        digest = hashlib.sha256(b"hello").hexdigest()
        snapshot = build_pipeline_snapshot(
            _state(), [_artifact(path=str(file_path), sha256=digest)]
        )
        result = verify_artifacts(snapshot)
        assert result["status"] == "verified"
        assert result["checked"] == 1
        assert result["missing"] == []
        assert result["mismatched"] == []

    def test_stale_when_file_missing(self, tmp_path: Path):
        snapshot = build_pipeline_snapshot(
            _state(), [_artifact(path=str(tmp_path / "gone.md"), sha256="0" * 64)]
        )
        result = verify_artifacts(snapshot)
        assert result["status"] == "stale"
        assert result["missing"]

    def test_stale_when_hash_mismatch(self, tmp_path: Path):
        file_path = tmp_path / "draft.md"
        file_path.write_text("changed", encoding="utf-8")
        snapshot = build_pipeline_snapshot(
            _state(), [_artifact(path=str(file_path), sha256="0" * 64)]
        )
        result = verify_artifacts(snapshot)
        assert result["status"] == "stale"
        assert result["mismatched"]

    def test_unverified_when_no_path(self):
        snapshot = build_pipeline_snapshot(_state(), [_artifact()])
        result = verify_artifacts(snapshot)
        assert result["status"] == "unverified"

    def test_directory_counts_as_checked(self, tmp_path: Path):
        snapshot = build_pipeline_snapshot(
            _state(), [_artifact(path=str(tmp_path), sha256=None)]
        )
        result = verify_artifacts(snapshot)
        assert result["status"] == "verified"
        assert result["checked"] == 1

    def test_no_artifacts_is_verified(self):
        snapshot = build_pipeline_snapshot(_state(), [])
        assert verify_artifacts(snapshot)["status"] == "verified"


class TestSafeProjectSegment:
    def test_strips_path_separators_and_dots(self):
        assert safe_project_segment("p1") == "p1"
        assert "/" not in safe_project_segment("../../etc")
        assert safe_project_segment("..") == "__"
        assert safe_project_segment("a b/c\\d") == "a_b_c_d"

    def test_empty_becomes_placeholder(self):
        assert safe_project_segment("") == "_"
