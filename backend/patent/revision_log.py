# ruff: noqa: UP006, UP007, UP035, UP045
"""交底书修订对话记录（对标 ``iteration_dialog_log.py``）。

append-only 的 Markdown 日志纯文本函数：每条含记录时间（本地 + UTC）、
kind（``merge`` 合并迭代 / ``correct`` 纠正迭代）、用户说明摘要、交付文件名、
合并/纠正摘要摘录；header 缺失自动补；**既有内容原样保留（不改不删）**。

typing 一律 Py3.8 原生形态（``Dict`` / ``List``）。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Tuple

KIND_LABELS: Dict[str, str] = {
    "merge": "合并迭代",
    "correct": "纠正迭代",
}

REVISION_LOG_HEADER = (
    "# 交底书修订对话记录\n\n"
    "> 每条含记录时间与本轮说明（合并 / 纠正两类）；append-only，请勿删除既有条目。\n\n"
)

_EMPTY = "（无）"


def _clean_list(value: Any) -> Tuple[str, ...]:
    if isinstance(value, str):
        items: Iterable[Any] = value.split(",")
    elif isinstance(value, (list, tuple)):  # noqa: UP038
        items = value
    else:
        items = ()
    return tuple(str(item).strip() for item in items if str(item).strip())


def append_revision_entry(
    existing: str,
    *,
    kind: str,
    user_summary: str = "",
    delivery_summary: str = "",
    artifacts: Any = (),
    local_time: str = "",
    utc_time: str = "",
) -> str:
    """在既有日志文本末尾追加一条修订对话记录，返回新文本（append-only）。

    非法 ``kind`` 抛 ``ValueError``；``existing`` 原有内容（含既有条目）原样保留；
    缺 header 时自动在最前补上。
    """
    if kind not in KIND_LABELS:
        raise ValueError(f"kind 必须为 merge 或 correct，得到: {kind!r}")
    base = str(existing or "")
    if "# 交底书修订对话记录" not in base:
        base = REVISION_LOG_HEADER + base
    if base and not base.endswith("\n"):
        base += "\n"
    if base and not base.endswith("\n\n"):
        base += "\n"
    label = KIND_LABELS[kind]
    artifact_list = _clean_list(artifacts)
    lines = [
        f"## {local_time.strip()}（UTC {utc_time.strip()}）· {label}",
        "",
        f"- 用户说明：{user_summary.strip() or _EMPTY}",
        f"- 交付文件：{'、'.join(artifact_list) if artifact_list else _EMPTY}",
        f"- {label}摘要：{delivery_summary.strip() or _EMPTY}",
    ]
    return base + "\n".join(lines) + "\n"


__all__ = [
    "KIND_LABELS",
    "REVISION_LOG_HEADER",
    "append_revision_entry",
]
