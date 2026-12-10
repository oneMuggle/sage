"""Task 5：research_project ↔ research_writing 桥接。

覆盖：
- links.resolve_passport_dir 在 workspace/.sage/ 下按 mtime 找最近护照目录
- store.bind_writing_session / get_bound_writing_session 双向查绑定
- state_machine 接受 IMPLEMENTATION → WRITING → OUTPUT 顺序推进
- router 增 POST/GET writing-session 端点
"""

from __future__ import annotations

import os
import uuid

import pytest

from backend.research_project.links import (
    bind_writing_session,
    get_bound_writing_session,
    resolve_passport_dir,
)
from backend.research_project.models import (
    PHASE_ORDER,
    OutputType,
    ResearchPhase,
    ResearchProject,
)
from backend.research_project.state_machine import validate_transition
from backend.research_project.store import ResearchProjectRepository

pytestmark = pytest.mark.unit


def _new_project(**overrides) -> ResearchProject:
    defaults = {
        "id": uuid.uuid4(),
        "title": "示例项目",
        "output_type": OutputType.PAPER,
        "current_phase": ResearchPhase.TOPIC_SELECTION,
        "workspace_id": None,
        "phases": (),
    }
    defaults.update(overrides)
    return ResearchProject(**defaults)


class TestResolvePassportDir:
    def test_finds_latest_passport(self, tmp_path) -> None:
        run_root = tmp_path / ".sage" / "literature" / "run-001" / "export" / "passport"
        run_root.mkdir(parents=True)
        (run_root / "manifest.json").write_text("{}", encoding="utf-8")
        assert resolve_passport_dir(None, str(tmp_path)) == str(run_root)

    def test_returns_none_when_missing(self, tmp_path) -> None:
        assert resolve_passport_dir(None, str(tmp_path)) is None

    def test_skips_passport_without_manifest(self, tmp_path) -> None:
        passport_dir = tmp_path / ".sage" / "literature" / "run-002" / "export" / "passport"
        passport_dir.mkdir(parents=True)
        assert resolve_passport_dir(None, str(tmp_path)) is None

    def test_picks_newer_passport_over_older(self, tmp_path) -> None:
        older = tmp_path / ".sage" / "lit-a" / "export" / "passport"
        newer = tmp_path / ".sage" / "lit-b" / "export" / "passport"
        older.mkdir(parents=True)
        newer.mkdir(parents=True)
        (older / "manifest.json").write_text("{}", encoding="utf-8")
        (newer / "manifest.json").write_text("{}", encoding="utf-8")
        # 显式设置目录 mtime：同秒内两次写入在粗粒度文件系统上可能打平，
        # 会让「按 mtime 取最新」变成文件系统遍历序（CI flake）。
        os.utime(older, (1_600_000_000, 1_600_000_000))
        os.utime(newer, (1_600_000_100, 1_600_000_100))
        result = resolve_passport_dir(None, str(tmp_path))
        assert result == str(newer)


class TestPhaseOrder:
    def test_writing_between_implementation_and_output(self) -> None:
        impl_idx = PHASE_ORDER.index(ResearchPhase.IMPLEMENTATION)
        writing_idx = PHASE_ORDER.index(ResearchPhase.WRITING)
        output_idx = PHASE_ORDER.index(ResearchPhase.OUTPUT)
        assert writing_idx == impl_idx + 1
        assert output_idx == writing_idx + 1

    def test_implementation_to_writing_allowed(self) -> None:
        validate_transition(ResearchPhase.IMPLEMENTATION, ResearchPhase.WRITING)

    def test_writing_to_output_allowed(self) -> None:
        validate_transition(ResearchPhase.WRITING, ResearchPhase.OUTPUT)


class TestWritingLinksStore:
    @pytest.fixture()
    def repo(self, tmp_path):
        from backend.data.database import Database

        db_path = tmp_path / "test.db"
        database = Database(str(db_path))
        repository = ResearchProjectRepository(database)
        repository.ensure_schema()
        return repository

    def test_bind_and_get_writing_session(self, repo) -> None:
        project = _new_project()
        repo.create(project)
        session_id = str(uuid.uuid4())
        bind_writing_session(repo, project.id, session_id)
        assert get_bound_writing_session(repo, project.id) == session_id

    def test_get_returns_none_when_unbound(self, repo) -> None:
        project = _new_project()
        repo.create(project)
        assert get_bound_writing_session(repo, project.id) is None

    def test_multiple_sessions_coexist(self, repo) -> None:
        project = _new_project()
        repo.create(project)
        first = str(uuid.uuid4())
        second = str(uuid.uuid4())
        bind_writing_session(repo, project.id, first)
        bind_writing_session(repo, project.id, second)
        result = get_bound_writing_session(repo, project.id)
        assert result == second
