"""anti-leakage 材料缺口标记提取测试。"""

from __future__ import annotations

import pytest

from backend.research_writing.anti_leakage import (
    extract_material_gaps,
    has_material_gap,
)

pytestmark = pytest.mark.unit


def test_extract_plain_and_noted_markers():
    text = "引言正文。方法部分 [MATERIAL GAP: 缺少实验参数] 待补。\n\n结果待补充 [MATERIAL GAP]。"
    gaps = extract_material_gaps(text)
    assert len(gaps) == 2
    assert gaps[0].note == "缺少实验参数"
    assert gaps[0].paragraph == 0
    assert "方法部分" in gaps[0].snippet
    assert gaps[1].note == ""
    assert gaps[1].paragraph == 1
    assert has_material_gap(text) is True


def test_extract_case_insensitive_and_fullwidth_colon():
    text = "讨论 [material gap：需要更多文献] 结束。"
    gaps = extract_material_gaps(text)
    assert len(gaps) == 1
    assert gaps[0].note == "需要更多文献"


def test_extract_no_marker_returns_empty():
    assert extract_material_gaps("普通正文，没有占位标记。") == ()
    assert has_material_gap("普通正文") is False
    assert has_material_gap("") is False


def test_extract_caps_at_max_gaps():
    text = "\n\n".join(
        f"第{index}段 [MATERIAL GAP] 占位。" for index in range(5)
    )
    gaps = extract_material_gaps(text, max_gaps=2)
    assert len(gaps) == 2
    assert gaps[0].paragraph == 0
    assert gaps[1].paragraph == 1


def test_extract_multiple_markers_in_one_sentence():
    text = "第一处 [MATERIAL GAP: 甲] 与第二处 [MATERIAL GAP: 乙] 同句。"
    gaps = extract_material_gaps(text)
    assert [gap.note for gap in gaps] == ["甲", "乙"]


def test_material_gap_to_dict():
    gap = extract_material_gaps("正文 [MATERIAL GAP: 缺数据] 结束。")[0]
    assert gap.to_dict() == {
        "note": "缺数据",
        "snippet": gap.snippet,
        "paragraph": 0,
    }


def test_extract_handles_punctuation_inside_note():
    text = "方法 [MATERIAL GAP: 缺数据。请补充] 待补。"
    gaps = extract_material_gaps(text)
    assert len(gaps) == 1
    assert gaps[0].note == "缺数据。请补充"
    assert "MATERIAL GAP" in gaps[0].snippet
    assert gaps[0].paragraph == 0
