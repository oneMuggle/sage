# ruff: noqa: UP006, UP007, UP035, UP045
"""软著材料 —— 源程序文档构建（docx_source）。

对照参考脚本 ``gen_source_layout``（2026-11-26 LLM_Multi 实测产物）：

1. 第 1 节：封面（软件名 42pt 居中 → 空 8 段 → 「源代码」48pt → 空 10 段），
   页眉「<软件全名>源代码 + 第 X 页 共 Y 页」；
2. ``add_section(NEW_PAGE)`` 后第 2 节：相同页面设置 + 连续行号
   （``w:lnNumType countBy=1 restart=continuous``），逐行代码段落
   （Times New Roman 10.5pt、固定行距 14pt）；
3. 第 2 节页眉经 python-docx 分节克隆继承第 1 节页眉（与参考产物一致）；
4. 保存前打开 ``w:updateFields``，Word 打开时自动刷新 PAGE/NUMPAGES 域。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence

from docx import Document
from docx.document import Document as DocumentObject
from docx.enum.section import WD_SECTION

from .docx_layout import (
    CODE_PT,
    SONG,
    TIMES,
    add_cover,
    add_line_numbering,
    enable_field_update,
    set_normal_body_style,
    set_page_setup,
    set_run_fonts,
    setup_header,
    style_code_paragraph,
)

SOURCE_SUBTITLE = "源代码"


def compose_full_name(software_name: str, version: Optional[str] = None) -> str:
    """拼接软著软件全名：``software_name + version``（version 可省）。

    Raises:
        ValueError: ``software_name`` 为空。
    """
    name = (software_name or "").strip()
    if not name:
        raise ValueError("software_name 不能为空")
    return name + (version or "").strip()


def source_header_text(full_name: str) -> str:
    """源程序文档页眉文字：``<软件全名>源代码``。"""
    return full_name + SOURCE_SUBTITLE


def source_filename(full_name: str) -> str:
    """源程序文档文件名。"""
    return full_name + "_源代码.docx"


def build_source_document(full_name: str, code_lines: Sequence[str]) -> DocumentObject:
    """构建源程序文档（封面 + 分节 + 行号代码段）。

    Raises:
        ValueError: ``full_name`` 为空。
    """
    name = (full_name or "").strip()
    if not name:
        raise ValueError("full_name 不能为空")

    doc = Document()
    set_normal_body_style(doc)
    set_page_setup(doc.sections[0])
    setup_header(doc, source_header_text(name))

    add_cover(doc, name, SOURCE_SUBTITLE, ascii_font=TIMES, east_font=SONG)

    sec2 = doc.add_section(WD_SECTION.NEW_PAGE)
    set_page_setup(sec2)
    add_line_numbering(sec2)

    for line in code_lines:
        para = doc.add_paragraph()
        run = para.add_run(line)
        set_run_fonts(run, TIMES, SONG, CODE_PT)
        style_code_paragraph(para)

    enable_field_update(doc)
    return doc


def write_source_docx(
    output_path: Path,
    full_name: str,
    code_lines: Sequence[str],
) -> Path:
    """构建源程序文档并写入 ``output_path``，返回该路径。"""
    doc = build_source_document(full_name, code_lines)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return output_path


__all__ = [
    "SOURCE_SUBTITLE",
    "build_source_document",
    "compose_full_name",
    "source_filename",
    "source_header_text",
    "write_source_docx",
]
