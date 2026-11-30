import tempfile
import uuid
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


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmpdir:
        database = Database(str(Path(tmpdir) / "test.db"))
        yield database


@pytest.fixture
def repo(db):
    repository = ResearchProjectRepository(db)
    repository.ensure_schema()
    return repository


def _make_project(title="测试项目", output_type=OutputType.PAPER):
    return ResearchProject(
        id=uuid.uuid4(),
        title=title,
        output_type=output_type,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=(),
    )


def test_create_and_get(repo):
    project = _make_project()
    repo.create(project)
    loaded = repo.get(project.id)
    assert loaded is not None
    assert loaded.title == "测试项目"
    assert loaded.output_type == OutputType.PAPER
    assert loaded.current_phase == ResearchPhase.TOPIC_SELECTION


def test_list_projects(repo):
    for i in range(3):
        repo.create(_make_project(title=f"项目{i}"))
    projects = repo.list_projects()
    assert len(projects) == 3


def test_get_nonexistent_returns_none(repo):
    assert repo.get(uuid.uuid4()) is None


def test_update_phase(repo):
    project = _make_project(title="阶段测试", output_type=OutputType.PATENT)
    repo.create(project)
    record = PhaseRecord(
        phase=ResearchPhase.TOPIC_SELECTION,
        status=PhaseStatus.COMPLETED,
        entered_at=None,
        completed_at=None,
        artifacts=(),
    )
    repo.update_phase(project.id, record)
    loaded = repo.get(project.id)
    assert any(
        p.phase == ResearchPhase.TOPIC_SELECTION and p.status == PhaseStatus.COMPLETED
        for p in loaded.phases
    )


def test_advance_phase(repo):
    project = _make_project()
    repo.create(project)
    repo.advance_phase(project.id, ResearchPhase.LITERATURE_REVIEW)
    loaded = repo.get(project.id)
    assert loaded.current_phase == ResearchPhase.LITERATURE_REVIEW
