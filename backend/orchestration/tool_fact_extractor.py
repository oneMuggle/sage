"""工具结果自动提取事实（2026-12-04，智能体能力优化 M4）。

scout agent 每轮工具调用返回后，对**结构化结果**（已知 JSON 键名）映射为
``NormalizedFact`` 三元组。无法识别的工具结果**不入账**（返回空列表）—— 遵循
fail-open 纪律：不猜、不落脏数据。

已知结构化形态（与工具实际返回对齐）：

- 搜索结果：``{"title": ..., "url": ..., "snippet": ...}``
- 文件片段：``{"path": ..., "content": ..., "line_range": ...}``
- 列表结果：``{"path": ..., "entries": [...]}``
- grep（P2-J）：``{"mode": "content", "matches": ["file:line:text", ...]}`` 或
  ``{"mode": "files", "files": [...], "root": ...}``
- glob（P2-J）：``{"pattern": ..., "root": ..., "files": [...], "num_files": n}``
- 符号（P2-J）：``{"query": ..., "matches": [{"name", "kind", "path", "line"}]}``

纪律：只处理 dict 形 JSON；非 JSON / 键名不匹配 / 内容为空 → 空列表。
"""
from __future__ import annotations

import json
import logging
import re
from typing import List, Optional

from backend.orchestration.fact_ledger import NormalizedFact

logger = logging.getLogger(__name__)

#: 单条 value 的字符上限 —— 避免把整个文件内容当一条事实入账
_MAX_VALUE_CHARS = 500

#: 单次 grep/符号搜索最多入账条数（其余命中视为噪音，由工具结果本身承载）
_MAX_SEARCH_FACTS = 3

#: 已知可提取的工具名集合（小写前缀匹配）
_KNOWN_TOOL_PREFIXES = (
    "web_search",
    "search",
    "read_file",
    "list_dir",
    "list_files",
    "grep",
    "find",
    "glob",
    "symbol",
)


def _truncate(text: str, limit: int = _MAX_VALUE_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def _extract_from_search(data: dict) -> Optional[NormalizedFact]:
    """搜索结果：``{title, url, snippet}`` 或 ``{title, link, ...}``。"""
    url = data.get("url") or data.get("link") or data.get("href")
    if not isinstance(url, str) or not url:
        return None
    title = str(data.get("title") or "")
    snippet = str(data.get("snippet") or data.get("excerpt") or data.get("content") or "")
    value_parts = [p for p in (title, snippet) if p]
    if not value_parts:
        return None
    value = " | ".join(value_parts)
    return NormalizedFact(
        subject=url,
        predicate="search_result",
        value=_truncate(value),
        source=None,
    )


def _extract_from_file(data: dict) -> Optional[NormalizedFact]:
    """文件片段：``{path, content, line_range}``。"""
    path = data.get("path") or data.get("file") or data.get("file_path")
    if not isinstance(path, str) or not path:
        return None
    content = str(data.get("content") or data.get("text") or "")
    if not content:
        return None
    line_range = data.get("line_range")
    if isinstance(line_range, (list, tuple)) and len(line_range) >= 2:  # noqa: UP038 - Py3.8 win7 LTS requires tuple form
        subject = f"{path}:L{line_range[0]}-L{line_range[1]}"
    else:
        subject = path
    return NormalizedFact(
        subject=subject,
        predicate="file_content",
        value=_truncate(content),
        source=path,
    )


def _extract_from_listing(data: dict) -> Optional[NormalizedFact]:
    """目录列表：``{path, entries: [...]}``。"""
    path = data.get("path") or data.get("directory") or data.get("dir")
    if not isinstance(path, str) or not path:
        return None
    entries = data.get("entries") or data.get("files") or data.get("items")
    if not isinstance(entries, list) or not entries:
        return None
    names = [str(e.get("name", e) if isinstance(e, dict) else e) for e in entries[:20]]
    return NormalizedFact(
        subject=path,
        predicate="directory_listing",
        value=", ".join(names),
        source=None,
    )


#: grep content 命中行格式：``path:line:text``。路径可能含 Windows 盘符冒号，
#: 因此以"首个 ``:<数字>:``"作路径/行号分隔（固定模式，无 ReDoS 面）。
_GREP_MATCH_RE = re.compile(r"^(.+?):(\d+):(.*)$", re.S)


def _extract_from_grep(data: dict) -> List[NormalizedFact]:
    """grep_search：content 模式 ``matches=["file:line:text"]``；files 模式路径列表。"""
    facts: List[NormalizedFact] = []
    matches = data.get("matches")
    if isinstance(matches, list):
        for raw in matches[:_MAX_SEARCH_FACTS]:
            text = str(raw or "").strip()
            if not text:
                continue
            parsed = _GREP_MATCH_RE.match(text)
            if parsed is not None:
                path, lineno, line_text = parsed.groups()
                subject = f"{path}:L{lineno}"
                value = line_text.strip() or text
            else:
                subject = text
                value = text
            facts.append(
                NormalizedFact(
                    subject=subject,
                    predicate="grep_match",
                    value=_truncate(value),
                    source=None,
                )
            )
        if facts:
            return facts
    files = data.get("files")
    if isinstance(files, list) and files:
        sample = ", ".join(str(p) for p in files[:5])
        facts.append(
            NormalizedFact(
                subject=str(data.get("root") or "grep_files"),
                predicate="grep_files",
                value=_truncate(f"{len(files)} 个文件: {sample}"),
                source=None,
            )
        )
    return facts


def _extract_from_glob(data: dict) -> Optional[NormalizedFact]:
    """glob_search：``{pattern, root, files, num_files}`` → 一条文件清单事实。"""
    files = data.get("files")
    pattern = data.get("pattern")
    if (
        not isinstance(files, list)
        or not files
        or not isinstance(pattern, str)
        or not pattern
    ):
        return None
    sample = ", ".join(str(p) for p in files[:5])
    count = data.get("num_files", len(files))
    return NormalizedFact(
        subject=f"glob:{pattern}",
        predicate="glob_files",
        value=_truncate(f"{count} 个文件: {sample}"),
        source=None,
    )


def _extract_from_symbol(data: dict) -> List[NormalizedFact]:
    """symbol_search：``matches=[{name, kind, path, line}]`` → 定义事实。"""
    matches = data.get("matches")
    if not isinstance(matches, list):
        return []
    facts: List[NormalizedFact] = []
    for item in matches[:_MAX_SEARCH_FACTS]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        path = str(item.get("path") or "").strip()
        if not name or not path:
            continue
        line = item.get("line")
        subject = f"{path}:L{line}" if isinstance(line, int) else path
        kind = str(item.get("kind") or "").strip()
        facts.append(
            NormalizedFact(
                subject=subject,
                predicate="symbol_definition",
                value=_truncate(f"{name} ({kind})" if kind else name),
                source=path,
            )
        )
    return facts


def extract_facts_from_tool(tool_name: str, tool_content: str) -> List[NormalizedFact]:
    """从工具调用结果提取结构化事实。

    无法识别的工具名或非 JSON 内容 → 空列表（不入账）。
    """
    if not tool_name or not tool_content:
        return []
    name_lower = tool_name.lower()
    if not any(name_lower.startswith(p) for p in _KNOWN_TOOL_PREFIXES):
        return []
    try:
        data = json.loads(tool_content)
    except (json.JSONDecodeError, TypeError, ValueError):
        return []
    if not isinstance(data, dict):
        return []

    facts: List[NormalizedFact] = []

    if name_lower.startswith(("web_search", "search")):
        result = _extract_from_search(data)
        if result is not None:
            facts.append(result)
    elif name_lower.startswith("read_file"):
        result = _extract_from_file(data)
        if result is not None:
            facts.append(result)
    elif name_lower.startswith("grep_search"):
        facts.extend(_extract_from_grep(data))
    elif name_lower.startswith("glob"):
        result = _extract_from_glob(data)
        if result is not None:
            facts.append(result)
    elif name_lower.startswith("symbol"):
        facts.extend(_extract_from_symbol(data))
    elif name_lower.startswith(("list_dir", "list_files", "find", "grep")):
        result = _extract_from_listing(data)
        if result is not None:
            facts.append(result)

    return facts


__all__ = ["extract_facts_from_tool"]
