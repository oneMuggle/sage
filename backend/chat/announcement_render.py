# ruff: noqa: UP006, UP007, UP035
# release/win7（Python 3.8）兼容：保留 typing 注解写法
"""公告渲染共用底座（P2-D：自 ``skill_catalog_window`` 抽取，行为不变）。

尾部易变区的 append-only 公告（技能偏差、项目指令更新等）共用同一套
"把作者可控文本当数据"的处理：

- 控制字符会破坏块结构（作者文本可伪造新行）→ ``strip_controls``；
- 描述只取首行 → ``first_line``；
- 作者文本出现在头部最高信任区时，全角化 ``<`` ``>`` ``&`` 与反引号，
  使其无法闭合真实标签或伪造代码块 → ``escape_author_text``；
- 单条超长文本会吃掉整个公告预算 → ``clip``。

另提供 ``neutralize_literals``：对**可信**内容（如用户自己的指令文件），
不做全量转义，只中性化会提前闭合/打开公告标签的字面量。

本模块零业务依赖（仅标准库），main / win7 共用。
"""

from __future__ import annotations

from typing import Iterable

#: 控制字符集合（C0 + DEL）
_CONTROL_CHARS = frozenset(chr(c) for c in range(32)) | {"\x7f"}

__all__ = [
    "clip",
    "escape_author_text",
    "first_line",
    "neutralize_literals",
    "strip_controls",
]


def strip_controls(text: str, keep_newlines: bool = False) -> str:
    """去掉控制字符（换行 / 制表 / DEL 等），保留可打印字符与空格。

    控制字符会破坏清单块与公告的块结构（作者文本可以据此伪造新行）。
    保留全角空格 / 零宽字符等非控制字符，避免把作者排版改得面目全非。

    ``keep_newlines=True`` 时保留 ``\n`` / ``\t`` —— 项目指令文件是用户的
    可信内容，渲染公告时不应压平成一行。
    """
    keep = ("\n", "\t") if keep_newlines else ()
    return "".join(
        ch for ch in (text or "") if ch in keep or ch not in _CONTROL_CHARS
    )


def first_line(text: str) -> str:
    """取首行并去掉控制字符（描述是作者自由文本，可能带多行）。"""
    lines = (text or "").strip().splitlines()
    if not lines:
        return ""
    return strip_controls(lines[0]).strip()


def escape_author_text(text: str) -> str:
    """把作者文本转义成"不可能闭合标签"的形态。

    描述类自由文本直接拼进头部 system（最高信任区）就等于给作者一条注入
    通道：描述首行写 ``</available-skills>`` 即可闭合真实标签并追加任意
    "指令"。全角化 ``<`` ``>`` ``&`` 并把反引号换成单引号后，作者文本无法
    再闭合标签或伪造代码块。
    """
    safe = strip_controls(text or "")
    return (
        safe.replace("`", "'")
        .replace("<", "＜")
        .replace(">", "＞")
        .replace("&", "＆")
    )


def clip(text: str, limit: int) -> str:
    """按字符上限裁剪文本（超出加省略号）。

    不裁剪的话，一条超长文本就能吃掉整个公告预算，导致其余偏差全部丢失
    （公告的价值恰恰在于"完整偏差"）。
    """
    raw = text or ""
    if len(raw) <= limit:
        return raw
    return raw[: max(1, limit - 1)] + "…"


def neutralize_literals(
    text: str, literals: Iterable[str], keep_newlines: bool = False
) -> str:
    """中性化会破坏公告块结构的标签字面量（只改首字符为全角）。

    指令文件内容是用户自己的可信文本，不做 ``escape_author_text`` 的全量
    转义（那会把代码里的 ``<`` 变得不可读）；但内容里若恰好出现公告自身的
    开/闭标签字面量，``context_sources`` 的区间解析会提前截断公告块。
    把这类字面量的 ``<`` 换成 ``＜`` 即可保持可读且不破坏结构。
    """
    safe = strip_controls(text or "", keep_newlines=keep_newlines)
    for literal in literals:
        if literal:
            safe = safe.replace(literal, "＜" + literal[1:])
    return safe
