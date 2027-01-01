# ruff: noqa: UP006, UP007, UP035, UP045
"""软著材料 —— OOXML 版式工具（docx_layout）。

移植自已验证的参考脚本 ``docx_utils.py``（2026-11-26 LLM_Multi 软著实测
产物），仅保留空白文档版式控制管线所需的部分，并做了两处收紧：

- 插入 ``w:sectPr`` / ``w:pPr`` / ``w:rPr`` 的元素（``w:lnNumType``、
  ``w:docGrid``、``w:pBdr``、``w:outlineLvl``、``w:rFonts``）一律按
  ECMA-376 schema 顺序插入（参考脚本为直接 append，Word 严格校验时
  可能触发修复提示）；
- 不包含模板克隆类辅助函数（模板填充管线不在本能力范围内）。

版式事实（对照参考产物）：A4 21×29.7cm，左右边距 3.17cm / 上下 2.54cm，
页眉距 1.5cm / 页脚距 1.75cm，版心宽 14.66cm，文档网格 linePitch=312；
正文 12pt / h1 16pt / h2 14pt；代码 Times New Roman 10.5pt 固定行距 14pt；
封面标题 42pt / 文种 48pt。
"""
from __future__ import annotations

from typing import Any, Optional, Tuple

from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, Twips

SONG = "宋体"
TIMES = "Times New Roman"

PAGE_W_CM = 21.0
PAGE_H_CM = 29.7
MARGIN_LR_CM = 3.17
MARGIN_TB_CM = 2.54
HEADER_DIST_CM = 1.5
FOOTER_DIST_CM = 1.75
CONTENT_W_CM = PAGE_W_CM - MARGIN_LR_CM * 2  # 14.66cm
DOC_GRID_LINE_PITCH = 312

BODY_PT = 12
H1_PT = 16
H2_PT = 14
HEADER_PT = 9
CODE_PT = 10.5
CODE_LINE_PT = 14  # 固定行距，约 50 行/页，符合软著源程序页行数规范
COVER_TITLE_PT = 42
COVER_SUBTITLE_PT = 48
COVER_TITLE_GAP = 8
COVER_SUBTITLE_GAP = 10

BODY_FIRST_LINE_TWIPS = 480  # 12pt × 2 字符
BODY_SPACE_AFTER_TWIPS = 156  # 0.5 行

# ECMA-376 子元素顺序表（测试以独立副本为 oracle，校验产出 XML）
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
RPR_ORDER: Tuple[str, ...] = (
    "w:rStyle",
    "w:rFonts",
    "w:b",
    "w:bCs",
    "w:i",
    "w:iCs",
    "w:caps",
    "w:smallCaps",
    "w:strike",
    "w:dstrike",
    "w:outline",
    "w:shadow",
    "w:emboss",
    "w:imprint",
    "w:noProof",
    "w:snapToGrid",
    "w:vanish",
    "w:webHidden",
    "w:color",
    "w:spacing",
    "w:w",
    "w:kern",
    "w:position",
    "w:sz",
    "w:szCs",
    "w:highlight",
    "w:u",
    "w:effect",
    "w:bdr",
    "w:shd",
    "w:fitText",
    "w:vertAlign",
    "w:rtl",
    "w:cs",
    "w:em",
    "w:lang",
    "w:eastAsianLayout",
    "w:specVanish",
    "w:oMath",
)
# ECMA-376 CT_Settings 基础元素顺序（w14 扩展如 docId/defaultImageDpi 不在序列内）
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

_THEME_FONT_ATTRS = ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme")


def _insert_in_order(parent: Any, element: Any, order: Tuple[str, ...]) -> None:
    """按 ``order``（qn 名序列）把 element 插到第一个更靠后的兄弟节点之前。"""
    tags = [qn(name) for name in order]
    if element.tag not in tags:
        parent.append(element)
        return
    later = set(tags[tags.index(element.tag) + 1 :])
    for child in parent:
        if child.tag in later:
            child.addprevious(element)
            return
    parent.append(element)


def _get_or_create_rfonts(rpr: Any) -> Any:
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        _insert_in_order(rpr, rfonts, RPR_ORDER)
    return rfonts


def _clear_theme_fonts(rfonts: Any) -> None:
    """清除主题字体引用，保证按显式字体渲染。"""
    for attr in _THEME_FONT_ATTRS:
        if rfonts.get(qn(attr)) is not None:
            del rfonts.attrib[qn(attr)]


def set_page_setup(section: Any) -> None:
    """A4、参考模板页边距与文档网格。"""
    section.page_width = Cm(PAGE_W_CM)
    section.page_height = Cm(PAGE_H_CM)
    section.left_margin = Cm(MARGIN_LR_CM)
    section.right_margin = Cm(MARGIN_LR_CM)
    section.top_margin = Cm(MARGIN_TB_CM)
    section.bottom_margin = Cm(MARGIN_TB_CM)
    section.header_distance = Cm(HEADER_DIST_CM)
    section.footer_distance = Cm(FOOTER_DIST_CM)
    set_doc_grid(section)


def set_doc_grid(section: Any, line_pitch: int = DOC_GRID_LINE_PITCH) -> None:
    sect_pr = section._sectPr
    grid = sect_pr.find(qn("w:docGrid"))
    if grid is None:
        grid = OxmlElement("w:docGrid")
        _insert_in_order(sect_pr, grid, SECTPR_ORDER)
    grid.set(qn("w:type"), "lines")
    grid.set(qn("w:linePitch"), str(line_pitch))


def add_line_numbering(section: Any) -> None:
    """为节启用连续行号（对应软著源程序页的 w:lnNumType）。"""
    sect_pr = section._sectPr
    numbering = sect_pr.find(qn("w:lnNumType"))
    if numbering is None:
        numbering = OxmlElement("w:lnNumType")
        _insert_in_order(sect_pr, numbering, SECTPR_ORDER)
    numbering.set(qn("w:countBy"), "1")
    numbering.set(qn("w:restart"), "continuous")


def set_run_fonts(
    run: Any,
    ascii_font: str,
    east_font: str,
    size_pt: Optional[float] = None,
    bold: Optional[bool] = None,
) -> None:
    """设置 run 的 ascii/eastAsia 字体、字号与加粗，并清除主题字体引用。"""
    run.font.name = ascii_font
    if size_pt is not None:
        run.font.size = Pt(size_pt)
    if bold is not None:
        run.font.bold = bold
    r_fonts = _get_or_create_rfonts(run._element.get_or_add_rPr())
    r_fonts.set(qn("w:ascii"), ascii_font)
    r_fonts.set(qn("w:hAnsi"), ascii_font)
    r_fonts.set(qn("w:eastAsia"), east_font)
    _clear_theme_fonts(r_fonts)


def set_outline_level(paragraph: Any, level: int) -> None:
    """设置段落大纲级别（0 起），供导航窗格/目录识别标题。"""
    ppr = paragraph._p.get_or_add_pPr()
    outline = ppr.find(qn("w:outlineLvl"))
    if outline is None:
        outline = OxmlElement("w:outlineLvl")
        _insert_in_order(ppr, outline, PPR_ORDER)
    outline.set(qn("w:val"), str(level))


def add_field_run(
    paragraph: Any,
    instr: str,
    cached: str = "1",
    font: Tuple[str, str] = (TIMES, SONG),
    size_pt: Optional[float] = None,
    bold: bool = False,
) -> None:
    """追加一个「begin/instrText/separate/缓存值/end」五段式域。"""

    def _new_run() -> Any:
        run = paragraph.add_run()
        set_run_fonts(run, font[0], font[1], size_pt, bold if bold else None)
        return run

    def _append_fld_char(run: Any, char_type: str) -> None:
        fld = OxmlElement("w:fldChar")
        fld.set(qn("w:fldCharType"), char_type)
        run._r.append(fld)

    _append_fld_char(_new_run(), "begin")
    instr_run = _new_run()
    instr_el = OxmlElement("w:instrText")
    instr_el.set(qn("xml:space"), "preserve")
    instr_el.text = instr
    instr_run._r.append(instr_el)
    _append_fld_char(_new_run(), "separate")
    cached_run = _new_run()
    cached_el = OxmlElement("w:t")
    cached_el.text = cached
    cached_run._r.append(cached_el)
    _append_fld_char(_new_run(), "end")


def add_bottom_border(paragraph: Any) -> None:
    """段落底边框（页眉横线）。"""
    ppr = paragraph._p.get_or_add_pPr()
    border = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "auto")
    border.append(bottom)
    _insert_in_order(ppr, border, PPR_ORDER)


def setup_header(doc: Any, text: str, east_font: str = SONG) -> None:
    """页眉：居中 + 底边框；左标题 + 右对齐制表位 + 「第 X 页 共 Y 页」域。"""
    section = doc.sections[0]
    header = section.header
    header.is_linked_to_previous = False
    para = header.paragraphs[0]
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    para.paragraph_format.tab_stops.add_tab_stop(Cm(CONTENT_W_CM), WD_TAB_ALIGNMENT.RIGHT)
    para.paragraph_format.space_after = Pt(0)
    add_bottom_border(para)

    run = para.add_run(text)
    set_run_fonts(run, east_font, east_font, HEADER_PT)

    run = para.add_run("\t 第 ")
    set_run_fonts(run, east_font, east_font, HEADER_PT)
    add_field_run(
        para,
        "PAGE  \\* Arabic  \\* MERGEFORMAT",
        "1",
        (east_font, east_font),
        HEADER_PT,
        bold=True,
    )
    run = para.add_run(" 页 共 ")
    set_run_fonts(run, east_font, east_font, HEADER_PT)
    add_field_run(
        para,
        "NUMPAGES  \\* Arabic  \\* MERGEFORMAT",
        "1",
        (east_font, east_font),
        HEADER_PT,
        bold=True,
    )
    run = para.add_run(" 页")
    set_run_fonts(run, east_font, east_font, HEADER_PT)


def enable_field_update(doc: Any) -> None:
    """打开文档时提示更新域（PAGE/NUMPAGES 页码立即可用）。"""
    settings = doc.settings.element
    if settings.find(qn("w:updateFields")) is None:
        update = OxmlElement("w:updateFields")
        update.set(qn("w:val"), "true")
        _insert_in_order(settings, update, SETTINGS_ORDER)


def set_normal_body_style(doc: Any, east_font: str = SONG) -> None:
    """设置 Normal 样式：宋体 12pt、两端对齐、关闭孤行控制。"""
    normal = doc.styles["Normal"]
    normal.font.name = east_font
    normal.font.size = Pt(BODY_PT)
    r_fonts = _get_or_create_rfonts(normal.element.get_or_add_rPr())
    r_fonts.set(qn("w:ascii"), east_font)
    r_fonts.set(qn("w:hAnsi"), east_font)
    r_fonts.set(qn("w:eastAsia"), east_font)
    normal.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    normal.paragraph_format.widow_control = False


def style_body_paragraph(paragraph: Any) -> None:
    """正文段落：两端对齐、首行缩进 2 字符（480 twips）、段后 156 twips。"""
    fmt = paragraph.paragraph_format
    fmt.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    fmt.first_line_indent = Twips(BODY_FIRST_LINE_TWIPS)
    fmt.space_after = Twips(BODY_SPACE_AFTER_TWIPS)
    fmt.space_before = Twips(0)


def style_heading_paragraph(paragraph: Any, level: int = 1) -> None:
    """标题段落：两端对齐、零段距、大纲级别（level 1 → 0，2 → 1）。"""
    fmt = paragraph.paragraph_format
    fmt.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    fmt.space_before = Twips(0)
    fmt.space_after = Twips(0)
    set_outline_level(paragraph, 0 if level == 1 else 1)


def style_code_paragraph(paragraph: Any) -> None:
    """代码段落：左对齐、无缩进、固定行距 14pt（约 50 行/页）。"""
    fmt = paragraph.paragraph_format
    fmt.alignment = WD_ALIGN_PARAGRAPH.LEFT
    fmt.first_line_indent = Twips(0)
    fmt.space_before = Twips(0)
    fmt.space_after = Twips(0)
    fmt.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    fmt.line_spacing = Pt(CODE_LINE_PT)


def add_cover(
    doc: Any,
    title: str,
    subtitle: str,
    *,
    ascii_font: str = SONG,
    east_font: str = SONG,
) -> None:
    """封面：标题 42pt 居中（后空 8 段）→ 文种 48pt 居中（后空 10 段）。"""
    para = doc.add_paragraph()
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = para.add_run(title)
    set_run_fonts(run, ascii_font, east_font, COVER_TITLE_PT)
    for _ in range(COVER_TITLE_GAP):
        doc.add_paragraph()
    para = doc.add_paragraph()
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = para.add_run(subtitle)
    set_run_fonts(run, ascii_font, east_font, COVER_SUBTITLE_PT)
    for _ in range(COVER_SUBTITLE_GAP):
        doc.add_paragraph()


__all__ = [
    "BODY_FIRST_LINE_TWIPS",
    "BODY_PT",
    "BODY_SPACE_AFTER_TWIPS",
    "CODE_LINE_PT",
    "CODE_PT",
    "CONTENT_W_CM",
    "COVER_SUBTITLE_PT",
    "COVER_TITLE_PT",
    "DOC_GRID_LINE_PITCH",
    "FOOTER_DIST_CM",
    "H1_PT",
    "H2_PT",
    "HEADER_DIST_CM",
    "HEADER_PT",
    "MARGIN_LR_CM",
    "MARGIN_TB_CM",
    "PAGE_H_CM",
    "PAGE_W_CM",
    "SONG",
    "TIMES",
    "add_bottom_border",
    "add_cover",
    "add_field_run",
    "add_line_numbering",
    "enable_field_update",
    "set_doc_grid",
    "set_normal_body_style",
    "set_outline_level",
    "set_page_setup",
    "set_run_fonts",
    "setup_header",
    "style_body_paragraph",
    "style_code_paragraph",
    "style_heading_paragraph",
]
