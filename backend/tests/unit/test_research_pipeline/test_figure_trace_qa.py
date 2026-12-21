# backend/tests/unit/test_research_pipeline/test_figure_trace_qa.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""图表 trace（figure_trace）+ 演示实测 QA（presentation_qa）测试。"""
from __future__ import annotations

import json
from pathlib import Path

from backend.research_pipeline.figure_trace import (
    cross_check_manuscript,
    parse_figure_table_trace,
    validate_trace_entries,
)
from backend.research_writing.presentation import build_pptx_from_outline
from backend.research_writing.presentation_qa import (
    BAND_EMPTY,
    BAND_FULL,
    BAND_OVERFLOW,
    BAND_SPARSE,
    BAND_SPILLAGE,
    classify_fill_ratio,
    evaluate_text_frame,
    inspect_pptx_bytes,
)


def _entry(**overrides):
    base = {
        "artifact_id": "fig1",
        "source_data": "results/ablation.csv",
        "transformation": {"script": "make_fig1.py", "hash": "a" * 64},
        "caption_claim": "图 1 显示稀疏检索器在深层更好",
        "supported_manuscript_claims": ["稀疏检索器在深层显著更好"],
        "limitations": ["仅两个数据集"],
    }
    base.update(overrides)
    return base


# ── parse ────────────────────────────────────────────────────


def test_parse_figure_table_trace_variants() -> None:
    raw = json.dumps([_entry()])
    assert len(parse_figure_table_trace(raw)) == 1
    fenced = "```json\n" + json.dumps({"figure_table_trace": [_entry()]}) + "\n```"
    assert len(parse_figure_table_trace(fenced)) == 1
    assert parse_figure_table_trace("not json") == []
    assert parse_figure_table_trace([_entry(), "junk"]) == [_entry()]


# ── validate ─────────────────────────────────────────────────


def test_validate_complete_entry_clean() -> None:
    assert validate_trace_entries([_entry()]) == []


def test_validate_missing_key_blocks_and_short_circuits() -> None:
    bad = _entry()
    del bad["source_data"]
    findings = validate_trace_entries([bad])
    assert [(f["code"], f["severity"]) for f in findings] == [
        ("missing_key", "block")
    ]


def test_validate_vague_transformation_untraceable() -> None:
    findings = validate_trace_entries(
        [_entry(transformation="computed manually")]
    )
    assert findings[0]["code"] == "untraceable_transformation"
    assert findings[0]["severity"] == "block"
    zh = validate_trace_entries([_entry(transformation="手工计算的均值")])
    assert zh[0]["code"] == "untraceable_transformation"


def test_validate_transformation_dict_requires_script_and_hash() -> None:
    findings = validate_trace_entries(
        [_entry(transformation={"script": "make_fig1.py"})]
    )
    assert findings[0]["code"] == "transformation_incomplete"
    # 精确指针（足够长的字符串）可接受。
    ok = validate_trace_entries(
        [_entry(transformation="见附录 A 的手工推导步骤（逐行可复算）")]
    )
    assert ok == []


def test_validate_empty_limitations_is_advisory_not_silent() -> None:
    findings = validate_trace_entries([_entry(limitations=[])])
    assert [(f["code"], f["severity"]) for f in findings] == [
        ("limitations_empty", "advisory")
    ]


def test_validate_malformed_lists_block() -> None:
    findings = validate_trace_entries([_entry(limitations="none")])
    assert findings[0]["code"] == "malformed_limitations"
    claims = validate_trace_entries(
        [_entry(supported_manuscript_claims="claim")]
    )
    assert claims[0]["code"] == "malformed_claims"


# ── cross_check --------------------------------------------------


def test_cross_check_ok_when_claims_and_limitations_visible() -> None:
    draft = (
        "稀疏检索器在深层显著更好（见 fig1）。"
        "局限：仅两个数据集。"
    )
    result = cross_check_manuscript([_entry()], draft)
    assert result["ok"] is True
    assert result["blocking"] == 0


def test_cross_check_flags_missing_claim_and_limitation() -> None:
    draft = "本文方法在深层更好（见 fig1）。"
    result = cross_check_manuscript([_entry()], draft)
    codes = {f["code"] for f in result["findings"]}
    assert "claim_not_in_manuscript" in codes
    assert "limitation_not_visible" in codes
    assert "artifact_used_not_listed" in codes
    assert result["ok"] is False


# ── presentation_qa ───────────────────────────────────────────


def test_classify_fill_ratio_bands() -> None:
    assert classify_fill_ratio(1.2) == BAND_OVERFLOW
    assert classify_fill_ratio(1.05) == BAND_SPILLAGE
    assert classify_fill_ratio(0.95) == BAND_FULL
    assert classify_fill_ratio(0.8) == BAND_SPARSE
    assert classify_fill_ratio(0.5) == BAND_EMPTY
    assert classify_fill_ratio("bogus") == BAND_EMPTY


def test_evaluate_text_frame_sparse_vs_overflow() -> None:
    sparse = evaluate_text_frame([("短句", None)], 400.0, 300.0, 18.0)
    assert sparse["band"] in (BAND_SPARSE, BAND_EMPTY)
    long_text = "很长的要点内容" * 60
    overflow = evaluate_text_frame([(long_text, None)], 200.0, 50.0, 18.0)
    assert overflow["band"] == BAND_OVERFLOW


def _talk_outline() -> dict:
    return {
        "kind": "talk",
        "title": "演示标题",
        "slides": [
            {"title": "标题页", "bullets": ["副标题"], "notes": ""},
            {
                "title": "背景",
                "bullets": ["第一条要点", "第二条要点"],
                "notes": "讲稿",
            },
            {
                "title": "结果",
                "bullets": ["关键数字 42%", "稳健性"],
                "notes": "",
            },
        ],
    }


def test_inspect_pptx_bytes_on_generated_deck(tmp_path: Path) -> None:
    pptx_path = build_pptx_from_outline(_talk_outline(), output_dir=str(tmp_path))
    qa = inspect_pptx_bytes(pptx_path.read_bytes())
    assert "error" not in qa
    assert qa["shape_count"] >= 3
    assert set(qa["bands"]) == {
        BAND_OVERFLOW,
        BAND_SPILLAGE,
        BAND_FULL,
        BAND_SPARSE,
        BAND_EMPTY,
    }
    assert isinstance(qa["ok"], bool)
    assert all("full_ratio" in shape for shape in qa["shapes"])


def test_inspect_pptx_bytes_invalid_input() -> None:
    qa = inspect_pptx_bytes(b"not a pptx")
    assert qa["ok"] is False
    assert qa["error"].startswith("pptx_unreadable")
