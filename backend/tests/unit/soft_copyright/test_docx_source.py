# ruff: noqa: UP006, UP007, UP035, UP045
"""docx_source 单元测试：OOXML 版式断言（对照参考产物规格）。

顺序校验用独立 oracle 表（不引用实现内的顺序常量），避免「实现与测试
共用同一张错表」的假绿。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Tuple

import pytest
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING, WD_TAB_ALIGNMENT
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from backend.soft_copyright.docx_source import (
    build_source_document,
    compose_full_name,
    source_filename,
    source_header_text,
    write_source_docx,
)

FULL_NAME = "示例软件V1.0"
CODE_LINES = ["import os", "", "def main():", "    print('hi')"]

# ECMA-376 CT_SectPr / CT_PPr 子元素顺序（独立 oracle）
SECTPR_ORDER: Tuple[str, ...] = (
    "w:headerReference",
    "w:footerReference",
    "w:footnotePr",
    "w:endnotePr",
    "w:type",
    "w:pgSz",
    "w:pgMar",
    "w:paperSrc",
    "w:pgBorders",
    "w:lnNumType",
    "w:pgNumType",
    "w:cols",
    "w:formProt",
    "w:vAlign",
    "w:noEndnote",
    "w:titlePg",
    "w:textDirection",
    "w:bidi",
    "w:rtlGutter",
    "w:docGrid",
    "w:printerSettings",
    "w:sectPrChange",
)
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
# ECMA-376 CT_Settings 基础元素顺序（独立 oracle；w14 扩展元素不在表内）
SETTINGS_ORDER: Tuple[str, ...] = (
    "w:writeProtection",
    "w:view",
    "w:zoom",
    "w:removePersonalInformation",
    "w:removeDateAndTime",
    "w:doNotDisplayPageBoundaries",
    "w:displayBackgroundShape",
    "w:printPostScriptOverText",
    "w:printFractionalCharacterWidth",
    "w:printFormsData",
    "w:embedTrueTypeFonts",
    "w:embedSystemFonts",
    "w:saveSubsetFonts",
    "w:saveFormsData",
    "w:mirrorMargins",
    "w:alignBordersAndEdges",
    "w:bordersDoNotSurroundHeader",
    "w:bordersDoNotSurroundFooter",
    "w:gutterAtTop",
    "w:hideSpellingErrors",
    "w:hideGrammaticalErrors",
    "w:activeWritingStyle",
    "w:proofState",
    "w:formsDesign",
    "w:attachedTemplate",
    "w:linkStyles",
    "w:stylePaneFormatFilter",
    "w:stylePaneSortMethod",
    "w:documentType",
    "w:mailMerge",
    "w:revisionView",
    "w:trackRevisions",
    "w:doNotTrackMoves",
    "w:doNotTrackFormatting",
    "w:documentProtection",
    "w:autoFormatOverride",
    "w:styleLockTheme",
    "w:styleLockQFSet",
    "w:defaultTabStop",
    "w:autoHyphenation",
    "w:consecutiveHyphenLimit",
    "w:hyphenationZone",
    "w:doNotHyphenateCaps",
    "w:showEnvelope",
    "w:summaryLength",
    "w:clickAndTypeStyle",
    "w:defaultTableStyle",
    "w:evenAndOddHeaders",
    "w:bookFoldRevPrinting",
    "w:bookFoldPrinting",
    "w:bookFoldPrintingSheets",
    "w:drawingGridHorizontalSpacing",
    "w:drawingGridVerticalSpacing",
    "w:displayHorizontalDrawingGridEvery",
    "w:displayVerticalDrawingGridEvery",
    "w:doNotUseMarginsForDrawingGridOrigin",
    "w:drawingGridHorizontalOrigin",
    "w:drawingGridVerticalOrigin",
    "w:doNotShadeFormData",
    "w:noPunctuationKerning",
    "w:characterSpacingControl",
    "w:printTwoOnOne",
    "w:strictFirstAndLastChars",
    "w:noLineBreaksAfter",
    "w:noLineBreaksBefore",
    "w:savePreviewPicture",
    "w:doNotValidateAgainstSchema",
    "w:saveInvalidXml",
    "w:ignoreMixedContent",
    "w:alwaysShowPlaceholderText",
    "w:doNotDemarcateInvalidXml",
    "w:saveXmlDataOnly",
    "w:useXSLTWhenSaving",
    "w:saveThroughXslt",
    "w:showXMLTags",
    "w:alwaysMergeEmptyNamespace",
    "w:updateFields",
    "w:hdrShapeDefaults",
    "w:footnotePr",
    "w:endnotePr",
    "w:compat",
    "w:docVars",
    "w:rsids",
    "m:mathPr",
    "w:attachedSchema",
    "w:themeFontLang",
    "w:clrSchemeMapping",
    "w:doNotIncludeSubdocsInStats",
    "w:doNotAutoCompressPictures",
    "w:forceUpgrade",
    "w:captions",
    "w:readModeInkLockDown",
    "w:smartTagType",
    "w:schemaLibrary",
    "w:shapeDefaults",
    "w:doNotEmbedSmartTags",
    "w:decimalSymbol",
    "w:listSeparator",
)


def _assert_children_ordered(element: Any, order: Tuple[str, ...], label: str) -> None:
    rank = {qn(name): index for index, name in enumerate(order)}
    indices = [rank[child.tag] for child in element if child.tag in rank]
    assert indices == sorted(indices), f"{label} 子元素顺序违反 ECMA-376 schema"


def _twips(value_cm: float) -> int:
    return Cm(value_cm).twips


def test_two_sections_with_reference_page_setup() -> None:
    doc = build_source_document(FULL_NAME, CODE_LINES)

    assert len(doc.sections) == 2
    for section in doc.sections:
        assert section.page_width.twips == _twips(21.0)
        assert section.page_height.twips == _twips(29.7)
        assert section.left_margin.twips == _twips(3.17)
        assert section.right_margin.twips == _twips(3.17)
        assert section.top_margin.twips == _twips(2.54)
        assert section.bottom_margin.twips == _twips(2.54)
        assert section.header_distance.twips == _twips(1.5)
        assert section.footer_distance.twips == _twips(1.75)


def test_doc_grid_lines_pitch_312_on_both_sections() -> None:
    doc = build_source_document(FULL_NAME, CODE_LINES)

    for sect_pr in doc.element.body.iter(qn("w:sectPr")):
        grid = sect_pr.find(qn("w:docGrid"))
        assert grid is not None
        assert grid.get(qn("w:type")) == "lines"
        assert grid.get(qn("w:linePitch")) == "312"


def test_linenum_only_on_code_section_with_continuous_count1() -> None:
    doc = build_source_document(FULL_NAME, CODE_LINES)

    sect_prs = list(doc.element.body.iter(qn("w:sectPr")))
    assert len(sect_prs) == 2
    cover_sect_pr, code_sect_pr = sect_prs

    assert cover_sect_pr.find(qn("w:lnNumType")) is None
    numbering = code_sect_pr.find(qn("w:lnNumType"))
    assert numbering is not None
    assert numbering.get(qn("w:countBy")) == "1"
    assert numbering.get(qn("w:restart")) == "continuous"


def test_sectpr_children_follow_schema_order() -> None:
    doc = build_source_document(FULL_NAME, CODE_LINES)

    sect_prs = list(doc.element.body.iter(qn("w:sectPr")))
    assert sect_prs
    for index, sect_pr in enumerate(sect_prs):
        _assert_children_ordered(sect_pr, SECTPR_ORDER, f"sectPr[{index}]")


def test_cover_paragraph_layout_and_fonts() -> None:
    doc = build_source_document(FULL_NAME, CODE_LINES)
    paragraphs = doc.paragraphs

    title = paragraphs[0]
    assert title.text == FULL_NAME
    assert title.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert title.runs[0].font.size == Pt(42)
    assert title.runs[0].font.name == "Times New Roman"
    assert title.runs[0]._element.rPr.rFonts.get(qn("w:eastAsia")) == "宋体"

    for index in range(1, 9):
        assert paragraphs[index].text == ""

    subtitle = paragraphs[9]
    assert subtitle.text == "源代码"
    assert subtitle.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert subtitle.runs[0].font.size == Pt(48)

    for index in range(10, 20):
        assert paragraphs[index].text == ""


def test_code_paragraphs_carry_lines_and_reference_format() -> None:
    doc = build_source_document(FULL_NAME, CODE_LINES)
    paragraphs = doc.paragraphs

    # 封面 20 段 + 分节符载体段 1 段 + 代码段
    assert len(paragraphs) == 21 + len(CODE_LINES)
    code_paragraphs = paragraphs[21:]
    assert [para.text for para in code_paragraphs] == CODE_LINES

    for para in code_paragraphs:
        fmt = para.paragraph_format
        assert fmt.alignment == WD_ALIGN_PARAGRAPH.LEFT
        assert fmt.first_line_indent == 0
        assert fmt.space_before == 0
        assert fmt.space_after == 0
        assert fmt.line_spacing_rule == WD_LINE_SPACING.EXACTLY
        assert fmt.line_spacing == Pt(14)
        run = para.runs[0]
        assert run.font.name == "Times New Roman"
        assert run.font.size == Pt(10.5)
        assert run._element.rPr.rFonts.get(qn("w:eastAsia")) == "宋体"
        assert run.font.bold is None


def test_header_contains_title_and_page_fields() -> None:
    doc = build_source_document(FULL_NAME, CODE_LINES)
    header = doc.sections[0].header

    assert header.is_linked_to_previous is False
    para = header.paragraphs[0]
    assert para.text.startswith(source_header_text(FULL_NAME))
    assert "第" in para.text
    assert " 页" in para.text

    field_types = [el.get(qn("w:fldCharType")) for el in para._p.iter(qn("w:fldChar"))]
    assert field_types == ["begin", "separate", "end", "begin", "separate", "end"]

    instr_texts = [el.text for el in para._p.iter(qn("w:instrText"))]
    assert len(instr_texts) == 2
    assert "PAGE" in instr_texts[0]
    assert "NUMPAGES" in instr_texts[1]
    for el in para._p.iter(qn("w:instrText")):
        assert el.get(qn("xml:space")) == "preserve"


def test_header_tab_stop_border_and_font_size() -> None:
    doc = build_source_document(FULL_NAME, CODE_LINES)
    para = doc.sections[0].header.paragraphs[0]

    tab_stops = list(para.paragraph_format.tab_stops)
    assert len(tab_stops) == 1
    assert tab_stops[0].alignment == WD_TAB_ALIGNMENT.RIGHT
    assert tab_stops[0].position.twips == _twips(14.66)

    border = para._p.pPr.find(qn("w:pBdr"))
    assert border is not None
    bottom = border.find(qn("w:bottom"))
    assert bottom is not None
    assert bottom.get(qn("w:val")) == "single"
    assert bottom.get(qn("w:sz")) == "6"

    title_run = para.runs[0]
    assert title_run.font.size == Pt(9)
    assert title_run.text == source_header_text(FULL_NAME)

    _assert_children_ordered(para._p.pPr, PPR_ORDER, "header pPr")


def test_second_section_shares_same_header() -> None:
    doc = build_source_document(FULL_NAME, CODE_LINES)

    first_text = doc.sections[0].header.paragraphs[0].text
    second_text = doc.sections[1].header.paragraphs[0].text
    assert second_text == first_text


def test_update_fields_enabled_in_settings() -> None:
    doc = build_source_document(FULL_NAME, CODE_LINES)

    update = doc.settings.element.find(qn("w:updateFields"))
    assert update is not None
    assert update.get(qn("w:val")) == "true"


def test_settings_children_follow_schema_order() -> None:
    doc = build_source_document(FULL_NAME, CODE_LINES)

    _assert_children_ordered(doc.settings.element, SETTINGS_ORDER, "settings")


def test_empty_code_lines_still_builds_two_sections() -> None:
    doc = build_source_document(FULL_NAME, [])

    assert len(doc.sections) == 2
    assert len(doc.paragraphs) == 21


def test_write_source_docx_roundtrip(tmp_path: Path) -> None:
    output = write_source_docx(tmp_path / "out" / "源代码.docx", FULL_NAME, CODE_LINES)

    assert output.exists()
    reopened = Document(str(output))
    assert len(reopened.sections) == 2
    assert reopened.paragraphs[0].text == FULL_NAME


def test_compose_full_name() -> None:
    assert compose_full_name("Sage 智能体", "V1.0") == "Sage 智能体V1.0"
    assert compose_full_name("Sage 智能体") == "Sage 智能体"
    assert compose_full_name("  Sage ", " V1.0 ") == "SageV1.0"


def test_compose_full_name_rejects_blank_name() -> None:
    with pytest.raises(ValueError, match="software_name"):
        compose_full_name("   ")


def test_build_rejects_blank_full_name() -> None:
    with pytest.raises(ValueError, match="full_name"):
        build_source_document("  ", CODE_LINES)


def test_header_text_and_filename_conventions() -> None:
    assert source_header_text(FULL_NAME) == "示例软件V1.0源代码"
    assert source_filename(FULL_NAME) == "示例软件V1.0_源代码.docx"
