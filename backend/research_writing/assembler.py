"""draft 汇编：按大纲顺序拼接已确认章节，生成整篇 Markdown 草稿。

汇编是确定性的：不调用 LLM，只做排序 + 拼接 + 状态门禁。
任何章节未确认都会抛出 :class:`AssemblerError`（带 missing 列表）。
"""

from __future__ import annotations

from typing import List, Optional


class AssemblerError(Exception):  # noqa: N818
    """汇编前置条件不满足。"""

    def __init__(self, message: str, missing: Optional[List[str]] = None):
        super().__init__(message)
        self.missing: List[str] = list(missing or [])


def assemble_draft(session) -> str:
    """把会话中已确认的章节按大纲顺序汇编为 Markdown 草稿。"""
    if session.outline is None:
        raise AssemblerError("大纲尚未生成，无法汇编")

    by_id = {state.section_id: state for state in session.sections}
    missing: List[str] = []
    for plan in session.outline.sections:
        state = by_id.get(plan.id)
        if state is None or not state.is_confirmed:
            missing.append(plan.id)
    if missing:
        raise AssemblerError(
            f"以下章节尚未确认，无法汇编: {missing}", missing=missing
        )

    parts = [f"# {session.title}"]
    for plan in sorted(session.outline.sections, key=lambda item: item.order):
        state = by_id[plan.id]
        body = state.content.strip()
        parts.append(f"## {plan.title}\n\n{body}")
    return "\n\n".join(parts)


__all__ = ["AssemblerError", "assemble_draft"]
