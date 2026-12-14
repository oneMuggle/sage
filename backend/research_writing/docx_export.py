"""把导出的 Markdown 稿件渲染为 DOCX——纯函数、无 LLM。

只解析本体系生成稿件的 Markdown 子集：``#``/``##``/``###`` 标题、空行
分隔的段落、``**bold**`` / ``*italic*`` 行内片段。字体设置沿用
``Times New Roman`` + ``SimSun``（eastAsia）口径。
"""

from __future__ import annotations

import io
import re
from typing import List

from docx import Document
from docx.oxml.ns import qn

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_INLINE_RE = re.compile(r"(\*\*.+?\*\*|\*[^*]+?\*)")
_BLOCK_SPLIT_RE = re.compile(r"\n\s*\n")

_LATIN_FONT = "Times New Roman"
_EAST_ASIA_FONT = "SimSun"


def _configure_fonts(doc) -> None:
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "Heading 3"):
        try:
            style = doc.styles[name]
        except KeyError:
            continue
        style.font.name = _LATIN_FONT
        rpr = style.element.rPr
        if rpr is None:
            continue
        rfonts = rpr.rFonts
        if rfonts is None:
            continue
        rfonts.set(qn("w:eastAsia"), _EAST_ASIA_FONT)


def _add_inline_runs(paragraph, text: str) -> None:
    for part in _INLINE_RE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            run = paragraph.add_run(part[2:-2])
            run.bold = True
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            run = paragraph.add_run(part[1:-1])
            run.italic = True
        else:
            paragraph.add_run(part)


def _split_blocks(markdown: str) -> List[str]:
    blocks: List[str] = []
    for raw in _BLOCK_SPLIT_RE.split((markdown or "").strip()):
        block = raw.strip("\n")
        if block.strip():
            blocks.append(block)
    return blocks


def render_docx(markdown: str) -> bytes:
    """Markdown 子集 → DOCX 字节（确定性，不访问文件系统）。"""
    doc = Document()
    _configure_fonts(doc)

    for block in _split_blocks(markdown):
        lines = [line for line in block.splitlines() if line.strip()]
        if len(lines) == 1:
            heading = _HEADING_RE.match(lines[0].strip())
            if heading:
                level = min(len(heading.group(1)), 3)
                doc.add_heading(heading.group(2).strip(), level=level)
                continue
        paragraph = doc.add_paragraph()
        for index, line in enumerate(lines):
            if index:
                paragraph.add_run().add_break()
            _add_inline_runs(paragraph, line.strip())

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


__all__ = ["render_docx"]
