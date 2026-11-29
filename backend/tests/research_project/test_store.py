import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.data.database import Database
from backend.research_project.models import (
    OutputType,
    PhaseRecord,
    PhaseStatus,
    ResearchPhase,
    ResearchProject,
)
from backend.research_project.store import ResearchProjectRepository


def _dt(day: int, hour: int = 0) -> datetime:
    return datetime(
        2026,
        1,
        day,
        hour,
        tzinfo=timezone.utc,  # noqa: UP017 — datetime.UTC 仅 Py3.11+
    )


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
    repository = ResearchProjectRepository(db)
    repository.ensure_schema()
    return repository


def test_create_and_get(repo):
    project_id = uuid.uuid4()
    project = ResearchProject(
        id=project_id,
        title="测试项目",
        output_type=OutputType.PAPER,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=(),
    )
    repo.create(project)
    loaded = repo.get(project_id)
    assert loaded is not None
    assert loaded.title == "测试项目"
    assert loaded.output_type == OutputType.PAPER
    assert loaded.current_phase == ResearchPhase.TOPIC_SELECTION


def test_round_trip_preserves_non_empty_phase_history(repo):
    project_id = uuid.uuid4()
    entered = _dt(1, 9)
    completed = _dt(2, 17)
    record = PhaseRecord(
        phase=ResearchPhase.TOPIC_SELECTION,
        status=PhaseStatus.COMPLETED,
        entered_at=entered,
        completed_at=completed,
        artifacts=("选题卡.pdf", "notes.md"),
    )
    project = ResearchProject(
        id=project_id,
        title="非空阶段历史",
        output_type=OutputType.PATENT,
        current_phase=ResearchPhase.LITERATURE_REVIEW,
        workspace_id="ws-1",
        phases=(record,),
        knowledge_scope="scope-1",
        created_at=_dt(1),
        updated_at=_dt(3),
    )
    repo.create(project)
    loaded = repo.get(project_id)
    assert loaded is not None
    assert loaded.phases == (record,)
    persisted = loaded.phases[0]
    assert persisted.phase == ResearchPhase.TOPIC_SELECTION
    assert persisted.status == PhaseStatus.COMPLETED
    assert persisted.entered_at == entered
    assert persisted.completed_at == completed
    assert persisted.artifacts == ("选题卡.pdf", "notes.md")
    assert loaded.workspace_id == "ws-1"
    assert loaded.knowledge_scope == "scope-1"


def test_list_projects_orders_by_updated_at_desc(repo):
    for day in (1, 2, 3):
        repo.create(
            ResearchProject(
                id=uuid.uuid4(),
                title=f"项目{day}",
                output_type=OutputType.PAPER,
                current_phase=ResearchPhase.TOPIC_SELECTION,
                workspace_id=None,
                phases=(),
                created_at=_dt(day),
                updated_at=_dt(day),
            )
        )
    titles = [p.title for p in repo.list_projects()]
    assert titles == ["项目3", "项目2", "项目1"]


def test_get_nonexistent_returns_none(repo):
    assert repo.get(uuid.uuid4()) is None


def test_advance_phase_updates_current_phase_and_timestamp(repo):
    project_id = uuid.uuid4()
    original_updated = _dt(1)
    repo.create(
        ResearchProject(
            id=project_id,
            title="阶段推进",
            output_type=OutputType.PAPER,
            current_phase=ResearchPhase.TOPIC_SELECTION,
            workspace_id=None,
            phases=(),
            created_at=_dt(1),
            updated_at=original_updated,
        )
    )
    repo.advance_phase(project_id, ResearchPhase.LITERATURE_REVIEW)
    loaded = repo.get(project_id)
    assert loaded is not None
    assert loaded.current_phase == ResearchPhase.LITERATURE_REVIEW
    assert loaded.updated_at > original_updated


def test_advance_phase_unknown_id_raises(repo):
    with pytest.raises(ValueError, match="not found"):
        repo.advance_phase(uuid.uuid4(), ResearchPhase.PLANNING)


def test_update_phase_replaces_record_and_bumps_timestamp(repo):
    project_id = uuid.uuid4()
    original_updated = _dt(1)
    active = PhaseRecord(
        phase=ResearchPhase.TOPIC_SELECTION,
        status=PhaseStatus.ACTIVE,
        entered_at=_dt(1),
        completed_at=None,
        artifacts=(),
    )
    pending = PhaseRecord(
        phase=ResearchPhase.LITERATURE_REVIEW,
        status=PhaseStatus.PENDING,
        entered_at=_dt(1),
        completed_at=None,
        artifacts=(),
    )
    repo.create(
        ResearchProject(
            id=project_id,
            title="阶段测试",
            output_type=OutputType.PATENT,
            current_phase=ResearchPhase.TOPIC_SELECTION,
            workspace_id=None,
            phases=(active, pending),
            created_at=_dt(1),
            updated_at=original_updated,
        )
    )
    completed = PhaseRecord(
        phase=ResearchPhase.TOPIC_SELECTION,
        status=PhaseStatus.COMPLETED,
        entered_at=_dt(1),
        completed_at=_dt(2),
        artifacts=("card.md",),
    )
    repo.update_phase(project_id, completed)
    loaded = repo.get(project_id)
    assert loaded is not None
    topic_records = [p for p in loaded.phases if p.phase == ResearchPhase.TOPIC_SELECTION]
    assert len(topic_records) == 1
    assert topic_records[0].status == PhaseStatus.COMPLETED
    assert topic_records[0].completed_at == _dt(2)
    assert topic_records[0].artifacts == ("card.md",)
    lit_records = [p for p in loaded.phases if p.phase == ResearchPhase.LITERATURE_REVIEW]
    assert len(lit_records) == 1
    assert loaded.updated_at > original_updated


def test_update_phase_unknown_id_raises(repo):
    record = PhaseRecord(
        phase=ResearchPhase.TOPIC_SELECTION,
        status=PhaseStatus.COMPLETED,
        entered_at=_dt(1),
        completed_at=None,
        artifacts=(),
    )
    with pytest.raises(ValueError, match="not found"):
        repo.update_phase(uuid.uuid4(), record)
