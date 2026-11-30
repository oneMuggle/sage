"""M1 端到端集成测试：创建项目 → 识别 gaps → 生成 topic cards → 渲染报告 → 推进阶段。"""

from __future__ import annotations

import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from backend.data.database import Database
from backend.research_project.feasibility_report import render_feasibility_report
from backend.research_project.models import (
    OutputType,
    PhaseRecord,
    PhaseStatus,
    ResearchGap,
    ResearchPhase,
    ResearchProject,
)
from backend.research_project.state_machine import (
    InvalidPhaseTransition,
    build_next_phase_record,
    validate_transition,
)
from backend.research_project.store import ResearchProjectRepository
from backend.research_project.topic_selection import TopicSelectionService

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def db():
    """为本次测试创建独立的临时 SQLite 数据库。"""
    with tempfile.TemporaryDirectory() as tmpdir:
        database = Database(str(Path(tmpdir) / "integration.db"))
        database.init_db()
        yield database


@pytest.fixture()
def repo(db):
    """初始化 schema 后返回仓储实例。"""
    r = ResearchProjectRepository(db)
    r.ensure_schema()
    return r


@pytest.fixture()
def mock_llm():
    return AsyncMock()


@pytest.fixture()
def topic_service(mock_llm):
    return TopicSelectionService(llm_client=mock_llm)


# ---------------------------------------------------------------------------
# 端到端集成测试
# ---------------------------------------------------------------------------


async def test_full_m1_workflow(repo, topic_service, mock_llm):
    """完整 M1 流水线：持久化 → gap 识别 → 卡片生成 → 报告渲染 → 阶段推进。"""

    # ── Step 1: 创建项目并持久化 ──────────────────────────────────────────────
    project_id = uuid.uuid4()
    project = ResearchProject(
        id=project_id,
        title="LLM 驱动的专利先验检索研究",
        output_type=OutputType.PAPER,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=(),
    )
    repo.create(project)

    persisted = repo.get(project_id)
    assert persisted is not None
    assert persisted.title == "LLM 驱动的专利先验检索研究"
    assert persisted.current_phase == ResearchPhase.TOPIC_SELECTION
    assert persisted.phases == ()

    # ── Step 2: 识别研究空白（LLM mock） ────────────────────────────────────────
    mock_llm.chat.return_value = """[
      {
        "description": "LLM 在专利先验检索中的系统性评估缺失",
        "evidence_refs": ["paper_001", "paper_002"],
        "theme": "LLM + 专利检索"
      },
      {
        "description": "跨语言专利语义对齐缺乏基准数据集",
        "evidence_refs": ["paper_003"],
        "theme": "跨语言专利"
      }
    ]"""
    literature_context = (
        "paper_001: 现有专利检索依赖关键词匹配，缺乏语义先验建模...\n"
        "paper_002: LLM 在法律领域应用广泛但专利先验检索尚无系统评估...\n"
        "paper_003: 跨语言专利检索以机器翻译为主，语义对齐基准缺失..."
    )
    gaps = await topic_service.identify_gaps(literature_context)
    assert len(gaps) == 2
    assert gaps[0].theme == "LLM + 专利检索"
    assert "paper_001" in gaps[0].evidence_refs
    assert gaps[1].theme == "跨语言专利"

    # ── Step 3: 生成选题卡片（LLM mock） ────────────────────────────────────────
    mock_llm.chat.return_value = """[
      {
        "title": "基于 LLM Agent 的专利先验检索方法",
        "research_question": "LLM Agent 能否替代人工完成专利先验检索中的相关性判断？",
        "gap_evidence": ["LLM 在专利先验检索中的系统性评估缺失"],
        "matched_pattern": "方法迁移",
        "feasibility": {
          "data_access": "high",
          "compute": "medium",
          "expertise": "medium",
          "time": "low"
        },
        "closest_prior_art": ["Smith 2024 - LLM for IP search"],
        "risk_notes": "LLM 幻觉可能影响检索准确性"
      },
      {
        "title": "跨语言专利语义对齐基准构建",
        "research_question": "如何构建多语言专利语义对齐的评测基准？",
        "gap_evidence": ["跨语言专利语义对齐缺乏基准数据集"],
        "matched_pattern": "问题重构",
        "feasibility": {
          "data_access": "medium",
          "compute": "high",
          "expertise": "high",
          "time": "medium"
        },
        "closest_prior_art": ["Zhang 2023 - Multilingual Patent Embeddings"],
        "risk_notes": "人工标注成本高"
      }
    ]"""
    cards = await topic_service.generate_topic_cards(gaps, domain_hint="计算机 + 知识产权")
    assert len(cards) == 2
    assert cards[0].matched_pattern == "方法迁移"
    assert cards[0].feasibility.data_access == "high"
    assert cards[1].matched_pattern == "问题重构"
    assert cards[1].feasibility.expertise == "high"

    # ── Step 4: 渲染可行性调研报告 ──────────────────────────────────────────────
    report = render_feasibility_report(
        project_title=project.title,
        gaps=gaps,
        cards=cards,
        literature_summary="本调研覆盖 3 篇核心文献，涉及 LLM 专利检索与跨语言对齐。",
    )
    assert "LLM 驱动的专利先验检索研究" in report
    assert "研究空白与机会" in report
    assert "推荐选题方向" in report
    assert "基于 LLM Agent 的专利先验检索方法" in report
    assert "跨语言专利语义对齐基准构建" in report
    assert "可行性评估" in report
    assert "充足" in report  # feasibility label for "high"

    # ── Step 5: 记录阶段产物并推进阶段 ──────────────────────────────────────────
    # 验证合法转换
    validate_transition(ResearchPhase.TOPIC_SELECTION, ResearchPhase.LITERATURE_REVIEW)

    # 写入 topic_selection 完成记录
    ts_record = PhaseRecord(
        phase=ResearchPhase.TOPIC_SELECTION,
        status=PhaseStatus.COMPLETED,
        entered_at=project.created_at,
        completed_at=datetime.now(timezone.utc),  # noqa: UP017 — datetime.UTC 仅 Py3.11+
        artifacts=("feasibility_report.md",),
    )
    repo.update_phase(project_id, ts_record)

    # 推进到下一阶段
    repo.advance_phase(project_id, ResearchPhase.LITERATURE_REVIEW)

    # ── Step 6: 验证最终持久化状态 ──────────────────────────────────────────────
    final = repo.get(project_id)
    assert final is not None
    assert final.current_phase == ResearchPhase.LITERATURE_REVIEW
    assert len(final.phases) == 1
    assert final.phases[0].phase == ResearchPhase.TOPIC_SELECTION
    assert final.phases[0].status == PhaseStatus.COMPLETED
    assert "feasibility_report.md" in final.phases[0].artifacts

    # list_projects 能返回该项目
    all_projects = repo.list_projects()
    assert any(p.id == project_id for p in all_projects)


async def test_invalid_phase_transition_raises(repo):
    """非法阶段转换（跳跃 / 后退）应抛出 InvalidPhaseTransition。"""
    project_id = uuid.uuid4()
    project = ResearchProject(
        id=project_id,
        title="阶段转换校验项目",
        output_type=OutputType.PATENT,
        current_phase=ResearchPhase.TOPIC_SELECTION,
        workspace_id=None,
        phases=(),
    )
    repo.create(project)

    # 跳跃两格非法
    with pytest.raises(InvalidPhaseTransition):
        validate_transition(ResearchPhase.TOPIC_SELECTION, ResearchPhase.PLANNING)

    # 后退非法
    with pytest.raises(InvalidPhaseTransition):
        validate_transition(ResearchPhase.LITERATURE_REVIEW, ResearchPhase.TOPIC_SELECTION)


async def test_report_renders_without_cards():
    """仅有 gaps、尚无 cards 时报告应正常渲染（cards 段落显示占位符）。"""
    gaps = [
        ResearchGap(
            description="缺少自动化专利先验检索评估",
            evidence_refs=("ref_001",),
            theme="专利检索",
        ),
    ]
    report = render_feasibility_report(
        project_title="空卡片报告测试",
        gaps=gaps,
        cards=[],
        literature_summary="文献分析进行中",
    )
    assert "空卡片报告测试" in report
    assert "研究空白与机会" in report
    assert "缺少自动化专利先验检索评估" in report
    assert "暂无选题卡片" in report


def test_build_next_phase_record_completed():
    """build_next_phase_record 在 completed=True 时应返回 COMPLETED 状态记录。"""
    now = datetime.now(timezone.utc)  # noqa: UP017 — datetime.UTC 仅 Py3.11+
    record = build_next_phase_record(
        phase=ResearchPhase.LITERATURE_REVIEW,
        completed=True,
        completed_at=now,
    )
    assert record.phase == ResearchPhase.LITERATURE_REVIEW
    assert record.status == PhaseStatus.COMPLETED
    assert record.completed_at == now


def test_build_next_phase_record_active():
    """build_next_phase_record 默认返回 ACTIVE 状态、无 completed_at。"""
    record = build_next_phase_record(phase=ResearchPhase.PLANNING)
    assert record.phase == ResearchPhase.PLANNING
    assert record.status == PhaseStatus.ACTIVE
    assert record.completed_at is None
