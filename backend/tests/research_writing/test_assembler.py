"""draft 汇编（顺序 / 缺章拒绝 / 无大纲）测试。"""

from __future__ import annotations

import uuid

import pytest

from backend.research_writing.assembler import AssemblerError, assemble_draft
from backend.research_writing.models import (
    SectionPlan,
    SectionState,
    SectionStatus,
    WritingOutline,
    WritingSession,
    WritingSessionStatus,
)

pytestmark = pytest.mark.unit


def _session(sections, outline=True, **overrides) -> WritingSession:
    defaults = {
        "id": uuid.uuid4(),
        "workspace_id": None,
        "workspace_path": "/tmp/ws",
        "ideation_session_id": None,
        "passport_dir": None,
        "template_id": "imrad",
        "title": "LLM 幻觉检测综述",
        "status": WritingSessionStatus.WRITING,
        "outline": WritingOutline(
            title="LLM 幻觉检测综述",
            sections=(
                SectionPlan(
                    id="intro", title="引言", summary="", source_keys=("p1",), order=1
                ),
                SectionPlan(
                    id="method", title="方法", summary="", source_keys=("p2",), order=0
                ),
            ),
        )
        if outline
        else None,
        "sections": tuple(sections),
    }
    defaults.update(overrides)
    return WritingSession(**defaults)


def _confirmed(section_id: str, content: str, position: int = 0) -> SectionState:
    return SectionState(
        section_id=section_id,
        position=position,
        status=SectionStatus.REVIEWED,
        content=content,
        word_count=len(content),
    )


def test_assemble_orders_sections_by_outline():
    session = _session(
        [
            _confirmed("intro", "引言正文 [cite:p1]。", position=1),
            _confirmed("method", "方法正文 [cite:p2]。", position=0),
        ]
    )
    draft = assemble_draft(session)

    assert draft.startswith("# LLM 幻觉检测综述")
    assert draft.index("## 方法") < draft.index("## 引言")
    assert "方法正文 [cite:p2]。" in draft
    assert "引言正文 [cite:p1]。" in draft


def test_assemble_rejects_unconfirmed_sections():
    session = _session(
        [
            _confirmed("intro", "引言"),
            SectionState(
                section_id="method",
                position=0,
                status=SectionStatus.DRAFTED,
                content="方法草稿",
            ),
        ]
    )
    with pytest.raises(AssemblerError, match="尚未确认") as excinfo:
        assemble_draft(session)
    assert excinfo.value.missing == ["method"]


def test_assemble_requires_outline():
    session = _session([], outline=False)
    with pytest.raises(AssemblerError, match="大纲尚未生成"):
        assemble_draft(session)
