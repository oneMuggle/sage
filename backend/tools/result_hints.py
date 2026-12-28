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

#: P3-T2：同一 read key 重读但文件已变（readFileState 变更提示）——并入 hint。
CHANGED_READ_HINT = "[注意：该文件自上次读取后已修改，以上为最新内容。]"


def read_page_hints(
    shown_start: int,
    shown_end: int,
    total_lines: int,
    truncated: bool,
    max_bytes: int,
    *,
    changed: bool = False,
) -> Tuple[Optional[int], str]:
    """分页读取的续读提示（+可选的「自上次读取后已修改」提示）。

    Args:
        shown_start: 已显示首行的 0-based 起始下标。
        shown_end: 已显示末行的排他边界（切片 end）。
        total_lines: 可读行数（调用方已剔除 split 尾随幻影行，review M1）。
        truncated: 是否因字节上限被截断——此时只加载了前 ``total_lines`` 行
            前缀，``offset/limit`` 只能在已加载前缀内切片、**无法越过截断边界**
            （review H1），提示绝不引导用 offset 读"剩余字节"，而是引导 grep_search。
        max_bytes: 字节上限（truncated=True 时用于文案）。
        changed: 该文件自上次读取后已修改（P3-T2 readFileState）→ 并入
            ``CHANGED_READ_HINT``；False 时输出与历史完全一致。

    Returns:
        ``(next_offset, hint)`` —— ``next_offset`` 为下一页 1-based ``offset``
        参数（无更多行时 ``None``）；``hint`` 为空串表示无需提示。
    """
    next_offset: Optional[int] = None
    hint = ""
    if shown_end < total_lines:
        next_offset = shown_end + 1
        suffix = ""
        if truncated:
            suffix = (
                f"（注：文件超过 {max_bytes} 字节，仅前 {total_lines} 行为可读前缀；"
                "更靠后的内容请用 grep_search 定位）"
            )
        hint = (
            f"[已显示第 {shown_start + 1}-{shown_end} 行（共 {total_lines} 行）；"
            f"用 offset={next_offset} 继续读取。]{suffix}"
        )
    elif truncated:
        hint = (
            f"[文件超过 {max_bytes} 字节，仅加载了前 {total_lines} 行前缀；"
            "offset/limit 无法越过截断边界——请用 grep_search 定位目标行。]"
        )
    if changed:
        hint = f"{hint}\n{CHANGED_READ_HINT}" if hint else CHANGED_READ_HINT
    return next_offset, hint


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


__all__ = [
    "CHANGED_READ_HINT",
    "glob_truncated_hint",
    "grep_truncated_hint",
    "read_page_hints",
]
