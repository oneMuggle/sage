"""写作模型测试。"""

from __future__ import annotations

import pytest

from backend.research_writing.models import (
    SectionPlan,
    SectionState,
    SectionStatus,
    WritingOutline,
    WritingSession,
    WritingSessionStatus,
    count_words,
    outline_from_dict,
)


def _make_outline_dict():
    return {
        "title": "测试标题",
        "sections": [
            {
                "id": "intro",
                "title": "引言",
                "summary": "背景与问题",
                "source_keys": ["paper1"],
                "order": 0,
            },
            {
                "id": "method",
                "title": "方法",
                "summary": "实验设计",
                "source_keys": ["paper2"],
                "order": 1,
            },
        ],
        "rejected_keys": ["bad_key"],
    }


def test_section_plan_to_dict():
    plan = SectionPlan(
        id="intro",
        title="引言",
        summary="背景",
        source_keys=("k1", "k2"),
        order=0,
    )
    result = plan.to_dict()
    assert result["id"] == "intro"
    assert result["source_keys"] == ["k1", "k2"]
    assert result["order"] == 0


def test_writing_outline_to_dict():
    outline = WritingOutline(
        title="论文",
        sections=(
            SectionPlan(id="s1", title="S1", summary="", source_keys=(), order=0),
        ),
        rejected_keys=("rk1",),
    )
    result = outline.to_dict()
    assert result["title"] == "论文"
    assert len(result["sections"]) == 1
    assert result["rejected_keys"] == ["rk1"]


def test_writing_outline_to_pipeline_dict():
    outline = WritingOutline(
        title="论文",
        sections=(
            SectionPlan(
                id="s1", title="S1", summary="概要", source_keys=("k1",), order=0
            ),
        ),
        rejected_keys=("rk1",),
    )
    result = outline.to_pipeline_dict()
    assert "rejected_keys" not in result
    assert result["sections"][0]["id"] == "s1"
    assert result["sections"][0]["source_keys"] == ["k1"]


def test_outline_from_dict_roundtrip():
    raw = _make_outline_dict()
    outline = outline_from_dict(raw)
    assert outline.title == "测试标题"
    assert len(outline.sections) == 2
    assert outline.sections[0].id == "intro"
    assert outline.sections[1].source_keys == ("paper2",)
    assert outline.rejected_keys == ("bad_key",)


def test_outline_from_dict_duplicate_section_id():
    raw = _make_outline_dict()
    raw["sections"][1]["id"] = "intro"
    with pytest.raises(ValueError, match="重复"):
        outline_from_dict(raw)


def test_outline_from_dict_invalid_section_id():
    raw = _make_outline_dict()
    raw["sections"][0]["id"] = "has space!"
    with pytest.raises(ValueError, match=r"只能含"):
        outline_from_dict(raw)


def test_outline_from_dict_empty_sections():
    with pytest.raises(ValueError, match="非空数组"):
        outline_from_dict({"title": "空", "sections": []})


def test_outline_from_dict_not_dict():
    with pytest.raises(ValueError, match="必须是对象"):
        outline_from_dict("not a dict")


def test_count_words_cjk():
    assert count_words("你好世界") == 4


def test_count_words_latin():
    assert count_words("hello world") == 2


def test_count_words_mixed():
    assert count_words("你好 hello 世界 world") == 6


def test_count_words_empty():
    assert count_words("") == 0
    assert count_words("   ") == 0


def test_section_state_is_confirmed():
    pending = SectionState(section_id="s", position=0, status=SectionStatus.PENDING)
    assert not pending.is_confirmed

    reviewed = SectionState(
        section_id="s", position=0, status=SectionStatus.REVIEWED
    )
    assert reviewed.is_confirmed

    final = SectionState(section_id="s", position=0, status=SectionStatus.FINAL)
    assert final.is_confirmed


def test_writing_session_defaults():
    import uuid

    session = WritingSession(
        id=uuid.uuid4(),
        workspace_id=None,
        workspace_path="/tmp/ws",
        ideation_session_id=None,
        passport_dir=None,
        template_id=None,
        title="测试",
        status=WritingSessionStatus.DRAFTING,
        outline=None,
    )
    assert session.sections == ()
    assert session.created_at is not None
