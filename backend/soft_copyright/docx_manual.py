# ruff: noqa: UP006, UP007, UP035, UP045
"""软著材料 —— 用户说明书文档构建（docx_manual）。

对照参考脚本 ``gen_manual_layout``（2026-11-26 LLM_Multi 实测产物）：

- 单节文档：封面（软件全名 42pt 居中 → 空 8 段 → 「用户说明书」48pt →
  空 10 段，ascii/eastAsia 字体均为宋体）后直接接正文块，无分节；
- 页眉「<软件名> <版本>用户说明书」（名称与版本之间有一个空格）；
- 块渲染：h1 16pt 加粗 outlineLvl 0 / h2 14pt 加粗 outlineLvl 1 /
  b 12pt 加粗 / p 12pt 常规，b 与 p 均首行缩进 480 twips、段后 156 twips；
- 保存前打开 ``w:updateFields``。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence, Tuple

from docx import Document
from docx.document import Document as DocumentObject

from .docx_layout import (
    BODY_PT,
    H1_PT,
    H2_PT,
    SONG,
    add_cover,
    enable_field_update,
    set_normal_body_style,
    set_page_setup,
    set_run_fonts,
    setup_header,
    style_body_paragraph,
    style_heading_paragraph,
)
from .manual_blocks import BLOCK_KINDS

MANUAL_SUBTITLE = "用户说明书"


def manual_header_text(software_name: str, version: Optional[str] = None) -> str:
    """说明书页眉文字：``<软件名> <版本>用户说明书``（版本可省）。

    Raises:
        ValueError: ``software_name`` 为空。
    """
    name = (software_name or "").strip()
    if not name:
        raise ValueError("software_name 不能为空")
    ver = (version or "").strip()
    if ver:
        return name + " " + ver + MANUAL_SUBTITLE
    return name + MANUAL_SUBTITLE


def manual_filename(full_name: str) -> str:
    """用户说明书文件名。"""
    return full_name + "_用户说明书.docx"


def build_manual_document(
    full_name: str,
    header_text: str,
    blocks: Sequence[Tuple[str, str]],
) -> DocumentObject:
    """构建用户说明书文档（封面 + 块渲染，单节）。

    Raises:
        ValueError: ``full_name`` / ``header_text`` 为空，或块类型未知。
    """
    name = (full_name or "").strip()
    if not name:
        raise ValueError("full_name 不能为空")
    header = (header_text or "").strip()
    if not header:
        raise ValueError("header_text 不能为空")
    for kind, _text in blocks:
        if kind not in BLOCK_KINDS:
            raise ValueError(f"未知块类型：{kind!r}")

    doc = Document()
    set_normal_body_style(doc)
    set_page_setup(doc.sections[0])
    setup_header(doc, header)
    add_cover(doc, name, MANUAL_SUBTITLE)

    for kind, text in blocks:
        para = doc.add_paragraph()
        run = para.add_run(text)
        if kind == "h1":
            set_run_fonts(run, SONG, SONG, H1_PT, True)
            style_heading_paragraph(para, level=1)
        elif kind == "h2":
            set_run_fonts(run, SONG, SONG, H2_PT, True)
            style_heading_paragraph(para, level=2)
        elif kind == "b":
            set_run_fonts(run, SONG, SONG, BODY_PT, True)
            style_body_paragraph(para)
        else:
            set_run_fonts(run, SONG, SONG, BODY_PT, False)
            style_body_paragraph(para)

    enable_field_update(doc)
    return doc


def write_manual_document(
    output_path: Path,
    full_name: str,
    header_text: str,
    blocks: Sequence[Tuple[str, str]],
) -> Path:
    """构建用户说明书并写入 ``output_path``，返回该路径。"""
    doc = build_manual_document(full_name, header_text, blocks)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return output_path


__all__ = [
    "MANUAL_SUBTITLE",
    "build_manual_document",
    "manual_filename",
    "manual_header_text",
    "write_manual_document",
]
