"""写作会话 SQLite 仓储测试。"""

from __future__ import annotations

import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.data.database import Database
from backend.research_writing.models import (
    SectionPlan,
    SectionState,
    SectionStatus,
    WritingOutline,
    WritingSession,
    WritingSessionStatus,
)
from backend.research_writing.store import WritingSessionRepository


def _dt(day: int, hour: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=timezone.utc)  # noqa: UP017


@pytest.fixture()
def db():
    with tempfile.TemporaryDirectory() as tmpdir:
        database = Database(str(Path(tmpdir) / "test.db"))
        database.init_db()
        try:
            yield database
        finally:
            database.close()


@pytest.fixture()
def repo(db):
    repository = WritingSessionRepository(db)
    repository.ensure_schema()
    return repository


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
        "created_at": _dt(1, 8),
        "updated_at": _dt(1, 8),
    }
    defaults.update(overrides)
    return WritingSession(**defaults)


def _make_outline() -> WritingOutline:
    return WritingOutline(
        title="大纲标题",
        sections=(
            SectionPlan(
                id="intro", title="引言", summary="背景", source_keys=("k1",), order=0
            ),
            SectionPlan(
                id="method",
                title="方法",
                summary="设计",
                source_keys=("k2",),
                order=1,
            ),
        ),
        rejected_keys=("bad",),
    )


def test_create_and_get(repo):
    session = _make_session()
    repo.create(session)
    loaded = repo.get(session.id)
    assert loaded is not None
    assert loaded.id == session.id
    assert loaded.title == "测试论文"
    assert loaded.status == WritingSessionStatus.DRAFTING


def test_get_nonexistent(repo):
    assert repo.get(uuid.uuid4()) is None


def test_create_with_outline_creates_pending_sections(repo):
    outline = _make_outline()
    session = _make_session(outline=outline)
    repo.create(session)

    loaded = repo.get(session.id)
    assert loaded is not None
    assert len(loaded.sections) == 2
    assert all(s.status == SectionStatus.PENDING for s in loaded.sections)
    assert loaded.sections[0].section_id == "intro"
    assert loaded.sections[1].section_id == "method"


def test_update_session(repo):
    session = _make_session()
    repo.create(session)

    from dataclasses import replace

    updated = replace(session, title="新标题", status=WritingSessionStatus.OUTLINED)
    repo.update_session(updated)

    loaded = repo.get(session.id)
    assert loaded.title == "新标题"
    assert loaded.status == WritingSessionStatus.OUTLINED


def test_update_session_not_found(repo):
    session = _make_session()
    with pytest.raises(ValueError, match="not found"):
        repo.update_session(session)


def test_update_section(repo):
    outline = _make_outline()
    session = _make_session(outline=outline)
    repo.create(session)

    new_state = SectionState(
        section_id="intro",
        position=0,
        status=SectionStatus.DRAFTED,
        content="这是引言正文。",
        word_count=10,
        verification={"ok": True},
        updated_at=_dt(2, 10),
    )
    repo.update_section(session.id, new_state)

    loaded = repo.get_section(session.id, "intro")
    assert loaded is not None
    assert loaded.status == SectionStatus.DRAFTED
    assert loaded.content == "这是引言正文。"
    assert loaded.word_count == 10
    assert loaded.verification == {"ok": True}


def test_update_section_not_found(repo):
    session = _make_session()
    repo.create(session)

    bad_state = SectionState(
        section_id="nonexistent",
        position=0,
        status=SectionStatus.DRAFTED,
    )
    with pytest.raises(ValueError, match="not found"):
        repo.update_section(session.id, bad_state)


def test_get_section(repo):
    outline = _make_outline()
    session = _make_session(outline=outline)
    repo.create(session)

    section = repo.get_section(session.id, "intro")
    assert section is not None
    assert section.section_id == "intro"
    assert section.status == SectionStatus.PENDING

    assert repo.get_section(session.id, "nonexistent") is None


def test_list_sections(repo):
    outline = _make_outline()
    session = _make_session(outline=outline)
    repo.create(session)

    sections = repo.list_sections(session.id)
    assert len(sections) == 2
    assert sections[0].section_id == "intro"
    assert sections[1].section_id == "method"
