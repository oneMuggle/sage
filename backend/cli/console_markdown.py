# ruff: noqa: PLR0911
"""行级 Markdown 终端渲染器（纯 stdlib）。

用于流式正文：按行缓冲，完整行立即渲染；代码围栏内不做行内样式；
非彩色模式只做结构转换（标题去 #、列表换 •、链接展开），不注入 ANSI。
"""
from __future__ import annotations

import re
from typing import List

_ANSI_RESET = "\x1b[0m"
_ANSI_BOLD = "\x1b[1m"
_ANSI_DIM = "\x1b[2m"
_ANSI_ITALIC = "\x1b[3m"
_ANSI_UNDERLINE = "\x1b[4m"
_ANSI_CYAN = "\x1b[36m"

_FENCE_RE = re.compile(r"^\s*(```+|~~~+)\s*([\w.+-]*)\s*$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_QUOTE_RE = re.compile(r"^(\s*)>\s?(.*)$")
_HR_RE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")

_INLINE_RE = re.compile(
    r"`(?P<code>[^`]+)`"
    r"|(?<![\w*])\*\*(?P<bold>[^*]+)\*\*(?![\w*])"
    r"|(?<![\w_])__(?P<bold2>[^_]+)__(?![\w_])"
    r"|(?<![\w*])\*(?P<ital>[^*\n]+)\*(?![\w*])"
    r"|(?<![\w_])_(?P<ital2>[^_\n]+)_(?![\w_])"
    r"|\[(?P<link_text>[^\]]+)\]\((?P<link_url>[^)]+)\)"
)


def _paint(text: str, code: str, enabled: bool) -> str:
    return f"{code}{text}{_ANSI_RESET}" if enabled else text


class MarkdownRenderer:
    """把 Markdown 文本流转换为终端文本流。"""

    def __init__(self, *, color: bool = False) -> None:
        self.color = color
        self._buffer = ""
        self._in_fence = False

    @property
    def pending(self) -> bool:
        return bool(self._buffer)

    def feed(self, text: str) -> str:
        """喂入一段增量文本，返回所有已完整行的渲染结果。"""
        if not text:
            return ""
        self._buffer += text
        if "\n" not in self._buffer:
            return ""
        parts = self._buffer.split("\n")
        self._buffer = parts.pop()
        rendered: List[str] = [self._render_line(line) for line in parts]
        if not rendered:
            return ""
        return "\n".join(rendered) + "\n"

    def flush(self) -> str:
        """输出未闭合的残余行（流结束/交互事件前调用）。"""
        if not self._buffer:
            return ""
        line = self._render_line(self._buffer)
        self._buffer = ""
        return line + "\n"

    # ── 行级 ────────────────────────────────────────────────────────────

    def _render_line(self, line: str) -> str:
        fence = _FENCE_RE.match(line)
        if fence:
            self._in_fence = not self._in_fence
            return _paint(line, _ANSI_DIM, self.color)

        if self._in_fence:
            return line

        heading = _HEADING_RE.match(line)
        if heading:
            level = len(heading.group(1))
            text = self._inline(heading.group(2))
            if not self.color:
                return text
            code = _ANSI_BOLD + (_ANSI_UNDERLINE if level <= 2 else "")
            return _paint(text, code, True)

        if _HR_RE.match(line):
            return "─" * 24

        quote = _QUOTE_RE.match(line)
        if quote:
            return f"{quote.group(1)}│ {self._inline(quote.group(2))}"

        bullet = _BULLET_RE.match(line)
        if bullet:
            return f"{bullet.group(1)}• {self._inline(bullet.group(2))}"

        return self._inline(line)

    # ── 行内 ────────────────────────────────────────────────────────────

    def _inline(self, text: str) -> str:
        out: List[str] = []
        last = 0
        for match in _INLINE_RE.finditer(text):
            out.append(text[last:match.start()])
            if match.group("code") is not None:
                out.append(_paint(match.group("code"), _ANSI_CYAN, self.color))
            elif match.group("bold") is not None or match.group("bold2") is not None:
                value = match.group("bold") or match.group("bold2") or ""
                out.append(_paint(value, _ANSI_BOLD, self.color))
            elif match.group("ital") is not None or match.group("ital2") is not None:
                value = match.group("ital") or match.group("ital2") or ""
                out.append(_paint(value, _ANSI_ITALIC, self.color))
            else:
                label = match.group("link_text") or ""
                url = match.group("link_url") or ""
                if self.color:
                    out.append(label + _paint(f" ({url})", _ANSI_DIM, True))
                else:
                    out.append(f"{label} ({url})")
            last = match.end()
        out.append(text[last:])
        return "".join(out)
