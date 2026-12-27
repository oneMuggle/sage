"""流水线护照路由测试（T4）：导出 / 边界列表 / 续接。

覆盖：导出写文件+追加边界 / 相对目录拒绝 / 边界列表审计轨迹 /
按 hash 定位续接 / 空库恢复 / 双续接 409 / 账本篡改 400 /
快照篡改 400 / 项目不符 400 / 状态冲突需 force / 分叉账本 409 /
产物 stale 仅提示。
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.data.database import Database
from backend.research_pipeline.passport_store import (
    ResetBoundaryRepository,
    SqliteResetBoundaryStore,
)
from backend.research_pipeline.router import create_research_pipeline_router
from backend.research_pipeline.store import PipelineStateRepository, SqliteStateStore

BASE = "/api/v1/research-pipeline"


class _Env:
    """一套独立的 db/store/reset-store/app，模拟一个 sage 会话。"""

    def __init__(self, tmp_path: Path, name: str, passport_root: Path):
        self.database = Database(str(tmp_path / f"{name}.db"))
        self.database.init_db()
        state_repo = PipelineStateRepository(self.database)
        state_repo.ensure_schema()
        self.store = SqliteStateStore(state_repo)
        boundary_repo = ResetBoundaryRepository(self.database)
        boundary_repo.ensure_schema()
        self.reset_store = SqliteResetBoundaryStore(boundary_repo)
        self.passport_root = passport_root
        app = FastAPI()
        app.include_router(
            create_research_pipeline_router(
                store=self.store,
                reset_boundary_store=self.reset_store,
                passport_root_factory=lambda: self.passport_root,
            )
        )
        self.client = TestClient(app)

    def close(self):
        self.database.close()


@pytest.fixture()
def env(tmp_path):
    instance = _Env(tmp_path, "main", tmp_path / "passports")
    try:
        yield instance
    finally:
        instance.close()


def _init(env, project_id="p1", start_stage="writing"):
    resp = env.client.post(
        f"{BASE}/init",
        json={"project_id": project_id, "start_stage": start_stage},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _export(env, project_id="p1", **body):
    return env.client.post(f"{BASE}/{project_id}/passport/export", json=body)


def _boundaries(env, project_id="p1"):
    resp = env.client.get(f"{BASE}/{project_id}/passport/boundaries")
    assert resp.status_code == 200, resp.text
    return resp.json()["entries"]


def _resume(env, project_id="p1", **body):
    return env.client.post(f"{BASE}/{project_id}/passport/resume", json=body)


class TestExport:
    def test_export_uninitialized_404(self, env):
        assert _export(env).status_code == 404

    def test_export_writes_file_and_ledger(self, env):
        _init(env)
        resp = _export(env)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert len(data["hash"]) == 12
        assert data["stage"] == "writing"
        assert data["next_stage"] == "pre_integrity"
        assert data["reset_tag"] == (
            f"[PASSPORT-RESET: hash={data['hash']}, "
            "stage=writing, next=pre_integrity]"
        )
        path = Path(data["path"])
        assert path.is_file()
        assert path.name == f"passport-{data['hash']}.json"
        entries = _boundaries(env)
        assert len(entries) == 1
        assert entries[0]["kind"] == "boundary"
        assert entries[0]["hash"] == data["hash"]
        assert entries[0]["stage"] == "writing"
        assert entries[0]["awaiting_resume"] is True

    def test_export_relative_dir_rejected(self, env):
        _init(env)
        assert _export(env, export_dir="relative/dir").status_code == 400

    def test_export_custom_dir(self, env, tmp_path):
        _init(env)
        target = tmp_path / "custom-out"
        resp = _export(env, export_dir=str(target))
        assert resp.status_code == 200, resp.text
        assert Path(resp.json()["path"]).parent == target


class TestResume:
    def test_boundaries_track_resume_consumption(self, env):
        _init(env)
        exported = _export(env).json()
        resumed = _resume(env, passport_path=exported["path"])
        assert resumed.status_code == 200, resumed.text
        entries = _boundaries(env)
        assert [e["kind"] for e in entries] == ["boundary", "resume"]
        assert entries[0]["awaiting_resume"] is False
        assert entries[1]["consumes_hash"] == exported["hash"]
        assert entries[1]["awaiting_resume"] is False

    def test_resume_by_hash_into_empty_session(self, tmp_path):
        env_a = _Env(tmp_path, "a", tmp_path / "passports")
        env_b = _Env(tmp_path, "b", tmp_path / "passports")
        try:
            _init(env_a)
            exported = _export(env_a).json()
            resumed = _resume(env_b, hash=exported["hash"])
            assert resumed.status_code == 200, resumed.text
            body = resumed.json()
            assert body["restored_stage"] == "writing"
            assert body["previous_stage"] is None
            assert body["ledger_seq"] == 1
            restored = env_b.client.get(f"{BASE}/p1").json()
            assert restored["current_stage"] == "writing"
            assert [cp["status"] for cp in restored["checkpoints"]] == ["pending"]
            entries = _boundaries(env_b)
            assert [e["kind"] for e in entries] == ["boundary", "resume"]
        finally:
            env_a.close()
            env_b.close()

    def test_resume_requires_exactly_one_locator(self, env):
        _init(env)
        assert _resume(env).status_code == 400
        assert (
            _resume(env, hash="abcdefabcdef", passport_path="/tmp/x.json")
            .status_code
            == 400
        )

    def test_resume_missing_passport_404(self, env):
        _init(env)
        assert _resume(env, hash="abcdefabcdef").status_code == 404

    def test_double_resume_409(self, env):
        _init(env)
        exported = _export(env).json()
        assert _resume(env, passport_path=exported["path"]).status_code == 200
        again = _resume(env, passport_path=exported["path"])
        assert again.status_code == 409

    def test_tampered_ledger_400(self, env):
        _init(env)
        exported = _export(env).json()
        path = Path(exported["path"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["reset_boundary"][0]["stage"] = "planning"
        path.write_text(json.dumps(data), encoding="utf-8")
        resp = _resume(env, passport_path=str(path))
        assert resp.status_code == 400
        assert "hash" in resp.json()["detail"]

    def test_tampered_snapshot_400(self, env):
        _init(env)
        exported = _export(env).json()
        path = Path(exported["path"])
        data = json.loads(path.read_text(encoding="utf-8"))
        data["snapshot"]["revision_round"] = 9
        path.write_text(json.dumps(data), encoding="utf-8")
        resp = _resume(env, passport_path=str(path))
        assert resp.status_code == 400
        assert "摘要" in resp.json()["detail"]

    def test_project_mismatch_400(self, env):
        _init(env)
        exported = _export(env).json()
        resp = _resume(env, project_id="p2", passport_path=exported["path"])
        assert resp.status_code == 400

    def test_state_conflict_requires_force(self, env):
        _init(env, start_stage="ideation")
        exported = _export(env).json()
        state = env.client.get(f"{BASE}/p1").json()
        cp = [c for c in state["checkpoints"] if c["stage"] == "ideation"][-1]
        assert (
            env.client.post(
                f"{BASE}/p1/checkpoints/{cp['id']}/confirm", json={}
            ).status_code
            == 200
        )
        assert env.client.post(f"{BASE}/p1/advance", json={}).status_code == 200
        conflict = _resume(env, passport_path=exported["path"])
        assert conflict.status_code == 409
        assert "force" in conflict.json()["detail"]
        # 409 不得留下 resume 审计痕迹
        assert [e["kind"] for e in _boundaries(env)] == ["boundary"]
        forced = _resume(env, passport_path=exported["path"], force=True)
        assert forced.status_code == 200, forced.text
        body = forced.json()
        assert body["previous_stage"] == "literature"
        assert body["restored_stage"] == "ideation"
        restored = env.client.get(f"{BASE}/p1").json()
        assert restored["current_stage"] == "ideation"

    def test_divergent_ledger_409(self, tmp_path):
        env_a = _Env(tmp_path, "a", tmp_path / "passports")
        env_b = _Env(tmp_path, "b", tmp_path / "passports")
        try:
            _init(env_a)
            file_a = _export(env_a).json()
            _init(env_b)
            _export(env_b)  # 本地账本已有不同边界
            resp = _resume(env_b, passport_path=file_a["path"])
            assert resp.status_code == 409
        finally:
            env_a.close()
            env_b.close()

    def test_stale_artifacts_are_advisory(self, env):
        _init(env)
        missing = str(Path(tempfile.gettempdir()) / "sage-missing-draft.md")
        recorded = env.client.post(
            f"{BASE}/p1/artifacts",
            json={
                "stage": "writing",
                "kind": "draft",
                "path": missing,
                "sha256": "0" * 64,
            },
        )
        assert recorded.status_code == 200, recorded.text
        exported = _export(env).json()
        assert exported["artifact_count"] == 1
        resumed = _resume(env, passport_path=exported["path"])
        assert resumed.status_code == 200, resumed.text
        verification = resumed.json()["verification"]
        assert verification["status"] == "stale"
        assert verification["missing"]


def test_snapshot_roundtrip_preserves_max_revision_rounds():
    from backend.research_pipeline.checkpoints import init_pipeline
    from backend.research_pipeline.passport import build_pipeline_snapshot
    from backend.research_pipeline.passport_router import _state_from_snapshot

    state = init_pipeline("p1", max_revision_rounds=4)
    snapshot = build_pipeline_snapshot(state, [])
    restored = _state_from_snapshot(snapshot)
    assert restored.max_revision_rounds == 4


def test_snapshot_roundtrip_preserves_auto_advance():
    from backend.research_pipeline.checkpoints import init_pipeline
    from backend.research_pipeline.passport import build_pipeline_snapshot
    from backend.research_pipeline.passport_router import _state_from_snapshot

    state = init_pipeline("p1", auto_advance=True)
    snapshot = build_pipeline_snapshot(state, [])
    restored = _state_from_snapshot(snapshot)
    assert restored.auto_advance is True
    assert restored.auto_advance_streak == 0
