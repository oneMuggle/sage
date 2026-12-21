"""LaTeX 导出：Markdown 子集 → 可编译 LaTeX 源（内嵌 references.bib）。

纯函数、无 LLM、无外部依赖（不要求安装 TeX 或 pandoc）。

- 支持稿件 Markdown 子集：``#``/``##``/``###`` 标题、空行段落、
  ``**bold**`` / ``*italic*`` 行内片段（与 ``docx_export`` 同口径）；
- ``[cite:key]`` → ``\\cite{bibkey}``（paper_key 安全化 + 冲突去重）；
- 被引文献生成 BibTeX 条目并内嵌 ``filecontents*`` 环境——单个 .tex 自足，
  ``pdflatex → bibtex → pdflatex ×2`` 即可成稿；稿件含中文时自动改用
  ``ctex`` 导言并返回 ``engine="xelatex"``（纯 ASCII 时为 ``pdflatex``）；
- 未知 key 保持 ``[cite:key]`` 原样并记入 ``unknown_keys``；
- ``References`` 小节整节跳过（由 BibTeX 生成）；``style`` 只做合法性校验
  （LaTeX 链路统一走 BibTeX + plain 样式，不区分 APA/IEEE 文本样式）。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

from .references import CITATION_RE, CITATION_RUN_RE, normalize_citation_style

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_INLINE_RE = re.compile(r"(\*\*.+?\*\*|\*[^*]+?\*)")
_BLOCK_SPLIT_RE = re.compile(r"\n\s*\n")
_PLACEHOLDER_RE = re.compile(r"\x00cite(\d+)\x00")

_LATEX_ESCAPES: Dict[str, str] = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}

_LATEX_TEMPLATE = (
    "\\begin{{filecontents*}}{{references.bib}}\n"
    "{bib_block}"
    "\\end{{filecontents*}}\n"
    "\\documentclass{{{document_class}}}\n"
    "{preamble}"
    "\\begin{{document}}\n"
    "\n"
    "{body}\n"
    "\n"
    "{bibliography}"
    "\\end{{document}}\n"
)

_LATIN_PREAMBLE = (
    "\\usepackage[utf8]{inputenc}\n"
    "\\usepackage{hyperref}\n"
    "\\usepackage{graphicx}\n"
)
#: 含中文稿件：ctex（需 XeLaTeX；inputenc 在 XeLaTeX 下不适用，故替换）
_CJK_PREAMBLE = (
    "\\usepackage{ctex}\n"
    "\\usepackage{hyperref}\n"
    "\\usepackage{graphicx}\n"
)

_SECTION_COMMANDS = ("section", "subsection", "subsubsection")
_YEAR_RE = re.compile(r"\d{4}")
_BIB_ENTITIES = (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"))


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= char <= "\u9fff" for char in (text or ""))


def _field(paper: Any, name: str, default: Any = None) -> Any:
    if isinstance(paper, dict):
        return paper.get(name, default)
    return getattr(paper, name, default)


def _author_list(paper: Any) -> List[str]:
    raw = _field(paper, "authors") or ()
    return [str(author).strip() for author in raw if str(author).strip()]


def _escape_latex(text: str) -> str:
    return "".join(_LATEX_ESCAPES.get(char, char) for char in (text or ""))


def _bib_clean(text: str) -> str:
    """BibTeX 字段清理：还原常见实体、去花括号/反斜杠，转义 LaTeX 特殊字符。

    ``% & _ # $`` 在 .bib/.bbl 里不转义会被当注释/对齐符/下标导致编译失败或截断。
    """
    cleaned = text or ""
    for entity, char in _BIB_ENTITIES:
        cleaned = cleaned.replace(entity, char)
    cleaned = cleaned.replace("{", "").replace("}", "").replace("\\", "")
    cleaned = " ".join(cleaned.split())
    for special in ("&", "%", "_", "#", "$"):
        cleaned = cleaned.replace(special, "\\" + special)
    return cleaned.replace("~", " ").replace("^", "")


def sanitize_bib_key(raw: str, used: set) -> str:
    """paper_key → 合法 BibTeX 键（字母数字/下划线/连字符；冲突加后缀）。"""
    base = re.sub(r"[^A-Za-z0-9_-]", "_", raw or "").strip("_") or "ref"
    if base[0].isdigit():
        base = "ref_" + base
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def render_bibtex_entry(paper: Any, bib_key: str) -> str:
    """单条 BibTeX 记录（有刊名用 @article，否则 @misc）。"""
    authors = [_bib_clean(author) for author in _author_list(paper) if author]
    title = _bib_clean(str(_field(paper, "title") or "")) or "Untitled"
    venue = _bib_clean(str(_field(paper, "venue") or ""))
    year_match = _YEAR_RE.search(str(_field(paper, "year") or ""))
    year = year_match.group(0) if year_match else "n.d."
    doi = _bib_clean(str(_field(paper, "doi") or ""))
    url = _bib_clean(str(_field(paper, "url") or ""))
    entry_type = "article" if venue else "misc"
    lines = [f"@{entry_type}{{{bib_key},"]
    if authors:
        lines.append("  author = {" + " and ".join(authors) + "},")
    lines.append("  title = {" + title + "},")
    if venue:
        lines.append("  journal = {" + venue + "},")
    lines.append("  year = {" + year + "},")
    if doi:
        lines.append("  doi = {" + doi + "},")
    elif url:
        lines.append("  url = {" + url + "},")
    lines.append("}")
    return "\n".join(lines)


def _restore_placeholders(text: str, tokens: Sequence[str]) -> str:
    def _replace(match: re.Match) -> str:
        index = int(match.group(1))
        return tokens[index] if 0 <= index < len(tokens) else ""

    return _PLACEHOLDER_RE.sub(_replace, text)


def _convert_inline(
    text: str,
    bib_by_key: Dict[str, str],
    unknown: List[str],
) -> str:
    """行内转换：引用先替为占位符 → LaTeX 转义 → 粗斜体 → 还原 \\cite。"""
    tokens: List[str] = []

    def _stash(match: re.Match) -> str:
        keys = CITATION_RE.findall(match.group(0))
        parts: List[str] = []
        for key in keys:
            bib_key = bib_by_key.get(key)
            if bib_key is None:
                if key not in unknown:
                    unknown.append(key)
                parts.append(_escape_latex(f"[cite:{key}]"))
            else:
                parts.append("\\cite{" + bib_key + "}")
        tokens.append(",".join(parts))
        return f"\x00cite{len(tokens) - 1}\x00"

    stashed = CITATION_RUN_RE.sub(_stash, text or "")
    escaped = _escape_latex(stashed)
    pieces: List[str] = []
    for part in _INLINE_RE.split(escaped):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            pieces.append(
                "\\textbf{" + _restore_placeholders(part[2:-2], tokens) + "}"
            )
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            pieces.append(
                "\\emph{" + _restore_placeholders(part[1:-1], tokens) + "}"
            )
        else:
            pieces.append(_restore_placeholders(part, tokens))
    return "".join(pieces)


def _convert_markdown(
    draft: str,
    bib_by_key: Dict[str, str],
    unknown: List[str],
) -> str:
    blocks: List[str] = []
    skipping_references = False
    for raw in _BLOCK_SPLIT_RE.split((draft or "").strip()):
        block = raw.strip("\n")
        if not block.strip():
            continue
        lines = [line for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        if len(lines) == 1:
            heading = _HEADING_RE.match(lines[0].strip())
            if heading:
                title = heading.group(2).strip()
                if title.lower() == "references":
                    skipping_references = True
                    continue
                skipping_references = False
                level = min(len(heading.group(1)), 3)
                command = _SECTION_COMMANDS[level - 1]
                blocks.append(
                    f"\\{command}*{{"
                    + _convert_inline(title, bib_by_key, unknown)
                    + "}"
                )
                continue
        if skipping_references:
            continue
        paragraph = " ".join(line.strip() for line in lines)
        blocks.append(_convert_inline(paragraph, bib_by_key, unknown))
    return "\n\n".join(blocks)


def render_latex_bundle(
    draft: str,
    papers: Sequence[Any],
    *,
    style: Optional[str] = "apa",
    document_class: str = "article",
) -> Dict[str, Any]:
    """把稿件 Markdown 子集渲染为 LaTeX 源 + 内嵌 BibTeX。

    返回 ``{"tex", "bib", "bib_keys", "unknown_keys", "style"}``；
    ``style`` 仅做合法性校验（LaTeX 链路统一 BibTeX + plain）。
    """
    normalized_style = normalize_citation_style(style)
    pool: Dict[str, Any] = {}
    for paper in papers or ():
        key = str(_field(paper, "paper_key") or "").strip()
        if key and key not in pool:
            pool[key] = paper

    bib_by_key: Dict[str, str] = {}
    used: set = set()
    for key in CITATION_RE.findall(draft or ""):
        if key in bib_by_key or key not in pool:
            continue
        bib_by_key[key] = sanitize_bib_key(key, used)

    unknown: List[str] = []
    body = _convert_markdown(draft, bib_by_key, unknown)

    entries = [
        render_bibtex_entry(pool[key], bib_key)
        for key, bib_key in bib_by_key.items()
    ]
    bib_text = "\n\n".join(entries) + ("\n" if entries else "")
    bibliography = (
        "\\bibliographystyle{plain}\n\\bibliography{references}\n" if entries else ""
    )
    has_cjk = _has_cjk(draft)
    tex = _LATEX_TEMPLATE.format(
        document_class=document_class,
        preamble=_CJK_PREAMBLE if has_cjk else _LATIN_PREAMBLE,
        bib_block=bib_text,
        body=body,
        bibliography=bibliography,
    )
    return {
        "tex": tex,
        "bib": bib_text,
        "bib_keys": dict(bib_by_key),
        "unknown_keys": unknown,
        "style": normalized_style,
        "engine": "xelatex" if has_cjk else "pdflatex",
    }


__all__ = [
    "render_bibtex_entry",
    "render_latex_bundle",
    "sanitize_bib_key",
]
