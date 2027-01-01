# ruff: noqa: UP006, UP007, UP035, UP045
"""docx_manual 单元测试：OOXML 版式断言（对照参考脚本 gen_manual_layout 规格）。

顺序校验用独立 oracle 表（不引用实现内的顺序常量）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Tuple

import pytest
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt

from backend.soft_copyright.docx_manual import (
    build_manual_document,
    manual_filename,
    manual_header_text,
    write_manual_document,
)

FULL_NAME = "示例软件V1.0"
HEADER = "示例软件 V1.0用户说明书"
BLOCKS = [
    ("h1", "1、引言"),
    ("h2", "1.1 编写目的"),
    ("b", "1）硬件环境"),
    ("p", "本文档是示例软件的用户说明书。"),
]

# ECMA-376 CT_PPr 子元素顺序（独立 oracle）
PPR_ORDER: Tuple[str, ...] = (
    "w:pStyle",
    "w:keepNext",
    "w:keepLines",
    "w:pageBreakBefore",
    "w:framePr",
    "w:widowControl",
    "w:numPr",
    "w:suppressLineNumbers",
    "w:pBdr",
    "w:shd",
    "w:tabs",
    "w:suppressAutoHyphens",
    "w:kinsoku",
    "w:wordWrap",
    "w:overflowPunct",
    "w:topLinePunct",
    "w:autoSpaceDE",
    "w:autoSpaceDN",
    "w:bidi",
    "w:adjustRightInd",
    "w:snapToGrid",
    "w:spacing",
    "w:ind",
    "w:contextualSpacing",
    "w:mirrorIndents",
    "w:suppressOverlap",
    "w:jc",
    "w:textDirection",
    "w:textAlignment",
    "w:textboxTightWrap",
    "w:outlineLvl",
    "w:divId",
    "w:cnfStyle",
    "w:rPr",
    "w:sectPr",
    "w:pPrChange",
)


def _assert_children_ordered(element: Any, order: Tuple[str, ...], label: str) -> None:
    rank = {qn(name): index for index, name in enumerate(order)}
    indices = [rank[child.tag] for child in element if child.tag in rank]
    assert indices == sorted(indices), f"{label} 子元素顺序违反 ECMA-376 schema"


def test_single_section_with_cover_and_paragraph_layout() -> None:
    doc = build_manual_document(FULL_NAME, HEADER, BLOCKS)
    paragraphs = doc.paragraphs

    assert len(doc.sections) == 1
    assert len(paragraphs) == 20 + len(BLOCKS)

    title = paragraphs[0]
    assert title.text == FULL_NAME
    assert title.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert title.runs[0].font.size == Pt(42)
    assert title.runs[0].font.name == "宋体"
    assert title.runs[0]._element.rPr.rFonts.get(qn("w:eastAsia")) == "宋体"

    for index in range(1, 9):
        assert paragraphs[index].text == ""

    subtitle = paragraphs[9]
    assert subtitle.text == "用户说明书"
    assert subtitle.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert subtitle.runs[0].font.size == Pt(48)

    for index in range(10, 20):
        assert paragraphs[index].text == ""

    assert [para.text for para in paragraphs[20:]] == [text for _kind, text in BLOCKS]


def test_block_rendering_matches_reference() -> None:
    doc = build_manual_document(FULL_NAME, HEADER, BLOCKS)
    h1, h2, bold, body = doc.paragraphs[20:24]

    h1_run = h1.runs[0]
    assert h1_run.font.size == Pt(16)
    assert h1_run.font.bold is True
    assert h1_run.font.name == "宋体"
    assert h1.alignment == WD_ALIGN_PARAGRAPH.JUSTIFY
    assert h1.paragraph_format.space_before == 0
    assert h1.paragraph_format.space_after == 0
    outline_h1 = h1._p.pPr.find(qn("w:outlineLvl"))
    assert outline_h1 is not None
    assert outline_h1.get(qn("w:val")) == "0"

    h2_run = h2.runs[0]
    assert h2_run.font.size == Pt(14)
    assert h2_run.font.bold is True
    outline_h2 = h2._p.pPr.find(qn("w:outlineLvl"))
    assert outline_h2 is not None
    assert outline_h2.get(qn("w:val")) == "1"

    bold_run = bold.runs[0]
    assert bold_run.font.bold is True
    assert bold.paragraph_format.first_line_indent.twips == 480
    assert bold.paragraph_format.space_after.twips == 156

    body_run = body.runs[0]
    assert body_run.font.size == Pt(12)
    assert body_run.font.bold is False
    assert body_run.font.name == "宋体"
    assert body.paragraph_format.first_line_indent.twips == 480
    assert body.paragraph_format.space_after.twips == 156


def test_ppr_children_follow_schema_order() -> None:
    doc = build_manual_document(FULL_NAME, HEADER, BLOCKS)

    for index in range(20, 24):
        _assert_children_ordered(doc.paragraphs[index]._p.pPr, PPR_ORDER, f"para[{index}]")


def test_header_contains_title_and_page_fields() -> None:
    doc = build_manual_document(FULL_NAME, HEADER, BLOCKS)

    para = doc.sections[0].header.paragraphs[0]
    assert para.text.startswith(HEADER)
    assert "第" in para.text
    assert " 页" in para.text
    field_types = [el.get(qn("w:fldCharType")) for el in para._p.iter(qn("w:fldChar"))]
    assert field_types == ["begin", "separate", "end", "begin", "separate", "end"]


def test_update_fields_enabled_in_settings() -> None:
    doc = build_manual_document(FULL_NAME, HEADER, BLOCKS)

    update = doc.settings.element.find(qn("w:updateFields"))
    assert update is not None
    assert update.get(qn("w:val")) == "true"


def test_empty_blocks_builds_cover_only() -> None:
    doc = build_manual_document(FULL_NAME, HEADER, [])

    assert len(doc.paragraphs) == 20
    assert doc.paragraphs[0].text == FULL_NAME


def test_build_rejects_blank_full_name() -> None:
    with pytest.raises(ValueError, match="full_name"):
        build_manual_document("  ", HEADER, BLOCKS)


def test_build_rejects_blank_header_text() -> None:
    with pytest.raises(ValueError, match="header_text"):
        build_manual_document(FULL_NAME, "  ", BLOCKS)


def test_build_rejects_unknown_block_kind() -> None:
    with pytest.raises(ValueError, match="块类型"):
        build_manual_document(FULL_NAME, HEADER, [("h3", "未知")])


def test_write_manual_document_roundtrip(tmp_path: Path) -> None:
    output = write_manual_document(tmp_path / "out" / "说明书.docx", FULL_NAME, HEADER, BLOCKS)

    assert output.exists()
    reopened = Document(str(output))
    assert len(reopened.sections) == 1
    assert reopened.paragraphs[0].text == FULL_NAME
    assert reopened.paragraphs[20].text == "1、引言"


def test_manual_header_text_conventions() -> None:
    assert manual_header_text("示例软件", "V1.0") == "示例软件 V1.0用户说明书"
    assert manual_header_text("示例软件") == "示例软件用户说明书"
    assert manual_header_text(" 示例软件 ", "  ") == "示例软件用户说明书"


def test_manual_header_text_rejects_blank_name() -> None:
    with pytest.raises(ValueError, match="software_name"):
        manual_header_text("   ", "V1.0")


def test_manual_filename_convention() -> None:
    assert manual_filename("示例软件V1.0") == "示例软件V1.0_用户说明书.docx"
