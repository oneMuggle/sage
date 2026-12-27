# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容
"""工具结果的「下一步」提示（2026-12-27，会话 0129a189 P1-1）。

对标 opencode `read.ts`「[Showing lines a-b of N. Use offset=X to continue.]」
与 pi `tools/grep.ts`「[N matches limit reached. Use limit=...]」：截断不是
死胡同——把「下一步怎么读」直接写进结果，让模型自己分页/收窄，而不是放弃
或退回 bash 重来。

纯函数模块：无 IO。调用方（ReadFileTool / GlobSearchTool / GrepSearchTool）
按需把返回值并入结果 payload（``next_offset`` / ``hint`` 字段）。
"""

from __future__ import annotations

from typing import Optional, Tuple


def read_page_hints(
    shown_start: int,
    shown_end: int,
    total_lines: int,
    truncated: bool,
    max_bytes: int,
) -> Tuple[Optional[int], str]:
    """分页读取的续读提示。

    Args:
        shown_start: 已显示首行的 0-based 起始下标。
        shown_end: 已显示末行的排他边界（切片 end）。
        total_lines: 文件（或按字节截断后文本）的总行数。
        truncated: 是否因字节上限被截断。
        max_bytes: 字节上限（truncated=True 时用于文案）。

    Returns:
        ``(next_offset, hint)`` —— ``next_offset`` 为下一页 1-based ``offset``
        参数（无更多行时 ``None``）；``hint`` 为空串表示无需提示。
    """
    if shown_end < total_lines:
        next_offset = shown_end + 1
        hint = (
            f"[已显示第 {shown_start + 1}-{shown_end} 行（共 {total_lines} 行）；"
            f"用 offset={next_offset} 继续读取。]"
        )
        return next_offset, hint
    if truncated:
        return None, (
            f"[文件超过 {max_bytes} 字节已按字节截断；"
            "用 offset/limit 分页读取剩余内容。]"
        )
    return None, ""


def grep_truncated_hint() -> str:
    """grep_search 结果被上限截断时的收窄建议。"""
    from backend.tools.search_tools import (
        GREP_CONTENT_MAX_MATCHES,
        GREP_FILES_MAX_MATCHES,
    )

    return (
        f"[结果已截断：content 模式上限 {GREP_CONTENT_MAX_MATCHES} 条匹配行 / "
        f"files 模式上限 {GREP_FILES_MAX_MATCHES} 个文件；收窄 pattern 或 path，"
        "或改用 output_mode=files 定位文件后再局部读取。]"
    )


def glob_truncated_hint() -> str:
    """glob_search 结果被上限截断时的收窄建议。"""
    from backend.tools.search_tools import GLOB_MAX_RESULTS

    return (
        f"[结果已截断：上限 {GLOB_MAX_RESULTS} 条；"
        "按子目录收窄 path 或细化 pattern。]"
    )


__all__ = ["glob_truncated_hint", "grep_truncated_hint", "read_page_hints"]
