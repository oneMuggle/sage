"""确定性压缩底座（P1）。

对标 openclaw ``compaction-floor.ts`` / hermes ``_build_static_fallback_summary``：
从被压缩段提取不依赖模型的关键信息 —— 最近用户消息原文、关键标识符
（spill locator / URL / 路径 / PR / SHA / 错误行）、最近 assistant 回复。
成功摘要后可作为附录提升保真；摘要失败时直接充当降级摘要正文。
"""

from __future__ import annotations

import re
from typing import List, Sequence

from backend.chat.compaction_support import (
    MessageLike,
    append_file_operations,
    msg_content,
    msg_role,
)

_FLOOR_OPEN = "<compaction-floor>"
_FLOOR_CLOSE = "</compaction-floor>"
_CONTINUATION_PREFIX = "[上下文已压缩]"

_IDENTIFIER_PATTERNS = (
    r"spill://[^\s)>\"']+",
    r"https?://[^\s)>\"']+",
    r"(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+",
    r"#[0-9]{2,6}\b",
    r"\b[0-9a-f]{7,40}\b",
    r"[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception):[^\n]{0,120}",
)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _recent_user_lines(
    messages: Sequence[MessageLike], max_users: int, budget: int
) -> List[str]:
    lines: List[str] = []
    used = 0
    for msg in reversed(messages):
        if msg_role(msg) != "user":
            continue
        content = msg_content(msg).strip()
        if not content or content.startswith(_CONTINUATION_PREFIX):
            continue
        line = "- " + _clip(content.replace("\n", " "), 400)
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line)
        if len(lines) >= max_users:
            break
    return list(reversed(lines))


def _identifier_lines(messages: Sequence[MessageLike], budget: int) -> List[str]:
    found: List[str] = []
    seen = set()
    for msg in messages:
        content = msg_content(msg)
        for pattern in _IDENTIFIER_PATTERNS:
            for match in re.findall(pattern, content):
                token = match.strip().rstrip(".,;:)")
                if not token or token in seen:
                    continue
                seen.add(token)
                found.append(token)
    lines: List[str] = []
    used = 0
    for token in found:
        line = "- " + token
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line)
    return lines


def _recent_assistant_lines(messages: Sequence[MessageLike], budget: int) -> List[str]:
    lines: List[str] = []
    used = 0
    for msg in reversed(messages):
        if msg_role(msg) != "assistant":
            continue
        content = msg_content(msg).strip()
        if not content or content.startswith(_CONTINUATION_PREFIX):
            continue
        line = "- " + _clip(content.replace("\n", " "), 200)
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line)
        if len(lines) >= 2:
            break
    return list(reversed(lines))


def build_compaction_floor(
    messages: Sequence[MessageLike],
    *,
    user_budget_chars: int = 1200,
    max_users: int = 3,
    identifier_budget_chars: int = 600,
    assistant_budget_chars: int = 400,
) -> str:
    """返回 ``<compaction-floor>`` 块；无内容时返回空串。"""
    sections: List[str] = []
    users = _recent_user_lines(messages, max_users, user_budget_chars)
    if users:
        sections.append("## 最近用户请求（逐字）\n" + "\n".join(users))
    identifiers = _identifier_lines(messages, identifier_budget_chars)
    if identifiers:
        sections.append("## 关键标识符\n" + "\n".join(identifiers))
    assistant = _recent_assistant_lines(messages, assistant_budget_chars)
    if assistant:
        sections.append("## 最近回复\n" + "\n".join(assistant))
    if not sections:
        return ""
    return _FLOOR_OPEN + "\n" + "\n".join(sections) + "\n" + _FLOOR_CLOSE


def floor_summary_content(messages: Sequence[MessageLike]) -> str:
    """降级摘要正文：续接前缀 + floor + 文件操作清单。"""
    body = "[上下文已压缩（摘要模型不可用，以下为确定性保留信息）]"
    floor = build_compaction_floor(messages)
    if floor:
        body = body + "\n\n" + floor
    return append_file_operations(body, messages)


__all__ = ["build_compaction_floor", "floor_summary_content"]
