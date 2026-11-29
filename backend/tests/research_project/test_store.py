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


def test_list_projects(repo):
    for i in range(3):
        repo.create(
            ResearchProject(
                id=uuid.uuid4(),
                title=f"项目{i}",
                output_type=OutputType.PAPER,
                current_phase=ResearchPhase.TOPIC_SELECTION,
                workspace_id=None,
                phases=(),
            )
        )
    projects = repo.list_projects()
    assert len(projects) == 3


def test_get_nonexistent_returns_none(repo):
    assert repo.get(uuid.uuid4()) is None


def test_update_phase(repo):
    project_id = uuid.uuid4()
    repo.create(
        ResearchProject(
            id=project_id,
            title="阶段测试",
            output_type=OutputType.PATENT,
            current_phase=ResearchPhase.TOPIC_SELECTION,
            workspace_id=None,
            phases=(),
        )
    )
    record = PhaseRecord(
        phase=ResearchPhase.TOPIC_SELECTION,
        status=PhaseStatus.COMPLETED,
        entered_at=None,
        completed_at=None,
        artifacts=(),
    )
    repo.update_phase(project_id, record)
    loaded = repo.get(project_id)
    assert any(
        p.phase == ResearchPhase.TOPIC_SELECTION and p.status == PhaseStatus.COMPLETED
        for p in loaded.phases
    )
