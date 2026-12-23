# ruff: noqa: UP006, UP007, UP035, UP045
"""交底书结构自检（对标 ``template_reference.md`` / ``disclosure_self_check.md``）。

确定性检查（advisory 为主，结构性缺失为 block）：

- 六章结构缺章 → block（``missing_chapter``）；
- 1.1 缺「检索说明」→ block（``missing_search_statement``）；
- 现有技术条目（含 CN 公开号的行）同行/后 3 行无 http(s) URL →
  warn（``missing_source_url``）；
- ``D1=未钉住`` 与逐特征表 D1 行并存 → warn（``d1_unpinned_conflict``）；
- 提到 D1 但无逐特征表 → warn（``d1_without_feature_table``）；
- 缺 1.1 / 1.2 小节标题 → warn（``missing_subsection``）。

typing 一律 Py3.8 原生形态（``Dict`` / ``List``）。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

from .novelty import parse_feature_table

BLOCK = "block"
WARN = "warn"

_CHAPTER_RE = re.compile(r"^(?:#{1,6}\s*)?([一二三四五六])、")
_PUB_RE = re.compile(
    r"(?:CN|US|EP|WO|JP|KR)\s?\d{6,}\s?[A-Z]?\d?(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://", re.IGNORECASE)
_D1_RE = re.compile(r"(?<![A-Za-z0-9])D1(?![A-Za-z0-9])")
_SUB_11_RE = re.compile(r"^(?:#{1,6}\s*)?1\.1(?=\s|[：:]|$)")
_SUB_12_RE = re.compile(r"^(?:#{1,6}\s*)?1\.2(?=\s|[：:]|$)")

REQUIRED_CHAPTERS = ("一", "二", "三", "四", "五", "六")
CHAPTER_NAMES = {
    "一": "技术背景与现有技术",
    "二": "本发明所要解决的技术问题",
    "三": "技术方案详细阐述",
    "四": "与现有技术相比的优点",
    "五": "技术关键点和欲保护点",
    "六": "其它",
}


def _finding(code: str, severity: str, detail: str) -> Dict[str, str]:
    return {"code": code, "severity": severity, "detail": detail}


def _chapter_positions(lines: List[str]) -> Dict[str, int]:
    found: Dict[str, int] = {}
    for index, line in enumerate(lines):
        match = _CHAPTER_RE.match(line.strip())
        if match and match.group(1) not in found:
            found[match.group(1)] = index
    return found


def _section_1_1(lines: List[str]) -> str:
    """取 1.1 小节正文（从 1.1 标题行到 1.2 标题行或下一章之前）。"""
    start = None
    for index, line in enumerate(lines):
        if _SUB_11_RE.match(line.strip()) and start is None:
            start = index
            break
    if start is None:
        return ""
    collected: List[str] = []
    for line in lines[start + 1 :]:
        stripped = line.strip()
        if _SUB_12_RE.match(stripped) or _CHAPTER_RE.match(stripped):
            break
        collected.append(line)
    return "\n".join(collected)


def _url_findings(lines: List[str]) -> List[Dict[str, str]]:
    """现有技术条目缺公开源 URL（同行/后 3 行无 http URL）→ warn。

    窗口在下一条公开号行处截断（不跨条目借 URL）；同一公开号在文内任一
    出现位置伴有 URL 即视为已给来源（例如 D1 点名行复述公开号，而带链接
    的条目在 1.1 列表里）。一行多个公开号逐个检查。
    """
    has_url_pubs = set()
    missing: List[str] = []
    for index, line in enumerate(lines):
        matches = list(_PUB_RE.finditer(line))
        if not matches:
            continue
        window_lines = [line]
        for probe in range(index + 1, min(index + 4, len(lines))):
            if _PUB_RE.search(lines[probe]):
                break
            window_lines.append(lines[probe])
        has_url = _URL_RE.search("\n".join(window_lines)) is not None
        for match in matches:
            pub = re.sub(r"\s+", "", match.group(0)).upper()
            if has_url:
                has_url_pubs.add(pub)
            else:
                missing.append(pub)
    findings: List[Dict[str, str]] = []
    reported = set()
    for pub in missing:
        if pub in has_url_pubs or pub in reported:
            continue
        reported.add(pub)
        findings.append(
            _finding(
                "missing_source_url",
                WARN,
                f"现有技术条目 {pub} 缺少公开源 URL（同行/后 3 行须有可核验链接）",
            )
        )
    return findings


def check_disclosure(text: str) -> Dict[str, Any]:
    """交底书结构自检；返回 ``{"findings": [...], "ok": bool}``（ok = 无 block）。"""
    raw = str(text or "")
    lines = raw.splitlines()
    findings: List[Dict[str, str]] = []

    positions = _chapter_positions(lines)
    for chapter in REQUIRED_CHAPTERS:
        if chapter not in positions:
            findings.append(
                _finding(
                    "missing_chapter",
                    BLOCK,
                    f"缺少第「{chapter}、{CHAPTER_NAMES[chapter]}」章",
                )
            )

    has_11 = any(_SUB_11_RE.match(line.strip()) for line in lines)
    has_12 = any(_SUB_12_RE.match(line.strip()) for line in lines)
    if not has_11:
        findings.append(
            _finding("missing_subsection", WARN, "缺少「1.1 现有技术」小节")
        )
    if not has_12:
        findings.append(
            _finding("missing_subsection", WARN, "缺少「1.2 现有技术存在的缺点」小节")
        )
    if has_11:
        section = _section_1_1(lines)
        if "检索说明" not in section:
            findings.append(
                _finding(
                    "missing_search_statement",
                    BLOCK,
                    "1.1 缺「检索说明」（实际渠道 + 检索词）",
                )
            )

    findings.extend(_url_findings(lines))

    rows = parse_feature_table(raw)
    if "D1=未钉住" in raw:
        has_d1_rows = any(
            "D1" in str(row.get("literature") or "").upper()
            and "D2" not in str(row.get("literature") or "").upper()
            for row in rows
        )
        if has_d1_rows:
            findings.append(
                _finding(
                    "d1_unpinned_conflict",
                    WARN,
                    "已写 D1=未钉住，但逐特征表仍有 D1 行（未钉住时区别应对材料/常规做法写）",
                )
            )
    if _D1_RE.search(raw) and not rows:
        findings.append(
            _finding(
                "d1_without_feature_table",
                WARN,
                "正文提到 D1 但没有逐特征表（写 1.1 前须先完成 D1 与 Fk 表）",
            )
        )

    ok = not any(item["severity"] == BLOCK for item in findings)
    return {"findings": findings, "ok": ok}


__all__ = [
    "BLOCK",
    "CHAPTER_NAMES",
    "REQUIRED_CHAPTERS",
    "WARN",
    "check_disclosure",
]
