import tempfile
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from backend.data.database import Database
from backend.research_project.feasibility_report import render_feasibility_report
from backend.research_project.models import OutputType, ResearchPhase
from backend.research_project.state_machine import validate_transition
from backend.research_project.store import ResearchProjectRepository
from backend.research_project.topic_selection import TopicSelectionService


@pytest.fixture
def db():
    with tempfile.TemporaryDirectory() as tmpdir:
        database = Database(str(Path(tmpdir) / "integration.db"))
        yield database


@pytest.fixture
def repo(db):
    r = ResearchProjectRepository(db)
    r.ensure_schema()
    return r


@pytest.mark.asyncio
async def test_full_m1_workflow(repo):
    from backend.research_project.models import ResearchProject

    project_id = uuid.uuid4()
    project = ResearchProject(
        id=project_id,
        title="LLM 驱动的专利检索研究",
        output_type=OutputType.PAPER,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=(),
    )
    repo.create(project)

    mock_llm = AsyncMock()
    mock_llm.chat.return_value = """[
      {
        "description": "LLM 在专利先验检索中的系统评估缺失",
        "evidence_refs": ["ref1"],
        "theme": "LLM+专利"
      }
    ]"""
    service = TopicSelectionService(llm_client=mock_llm)
    gaps = await service.identify_gaps("文献摘要上下文...")
    assert len(gaps) == 1

    report = render_feasibility_report(
        project_title=project.title,
        gaps=gaps,
        cards=[],
        literature_summary="文献分析进行中",
    )
    assert "LLM 驱动的专利检索研究" in report
    assert "研究空白与机会" in report

    validate_transition(ResearchPhase.TOPIC_SELECTION, ResearchPhase.LITERATURE_REVIEW)
