"""修订补丁：作者提出的文本改动，确定性应用到稿件（P1-3）。

闭环断裂点：修订教练只对话不改稿。补丁由**作者**填写（苏格拉底契约不变），
应用时在稿件中唯一命中 ``old_text`` 并替换为 ``new_text``；轮次 delta 摘要
由已应用补丁确定性地推导，不再依赖 LLM 对聊天记录的复述。
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, timezone
from typing import Sequence, Tuple

from .models import (
    CoachError,
    CoachStatus,
    RevisionPatch,
    RevisionSession,
    make_patch_id,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)  # noqa: UP017


def _locate(draft: str, old_text: str) -> Tuple[int, int]:
    """在稿件中唯一定位 old_text，返回 [start, end)。

    - 先精确匹配，并要求全文唯一；
    - 未命中时剥离双方空白（任意位置的空白差异都容忍），在剥离后的
      文本中定位并映射回原稿索引（仍要求唯一）；
    - 0 处 / 多处命中都抛 CoachError（宁可不改，不可误改）。
    """
    exact = draft.find(old_text)
    if exact != -1:
        if draft.find(old_text, exact + 1) != -1:
            raise CoachError("原文片段在稿件中出现多次，请提供更长的唯一片段")
        return exact, exact + len(old_text)

    squeezed_old = re.sub(r"\s+", "", old_text)
    if not squeezed_old:
        raise CoachError("原文片段为空")

    positions = []
    chars = []
    for index, char in enumerate(draft):
        if not char.isspace():
            chars.append(char)
            positions.append(index)
    squeezed_draft = "".join(chars)

    first = squeezed_draft.find(squeezed_old)
    if first == -1:
        raise CoachError("未在稿件中找到原文片段，请确认补丁内容与稿件一致")
    if squeezed_draft.find(squeezed_old, first + 1) != -1:
        raise CoachError("原文片段在稿件中出现多次，请提供更长的唯一片段")
    start = positions[first]
    end = positions[first + len(squeezed_old) - 1] + 1
    return start, end


def propose_patch(
    session: RevisionSession,
    old_text: str,
    new_text: str,
    roadmap_item: str = "",
    rationale: str = "",
) -> RevisionSession:
    """登记一条作者补丁（不修改稿件）。

    Raises
    ------
    CoachError
        会话非 ACTIVE、无进行中轮次、原文为空、原文与新文相同，
        或 roadmap_item 不在路线图中时抛出。
    """
    if session.status != CoachStatus.ACTIVE:
        raise CoachError(f"会话状态为 {session.status.value}，不能提议补丁")
    open_round = session.open_round
    if open_round is None:
        raise CoachError("当前没有进行中的修订轮次")

    normalized_old = (old_text or "").strip()
    normalized_new = (new_text or "").strip()
    if not normalized_old:
        raise CoachError("原文片段不能为空")
    if normalized_old == normalized_new:
        raise CoachError("新文与原文相同，未产生修改")

    item = (roadmap_item or "").strip()
    if item and item not in session.roadmap:
        raise CoachError(f"路线图项不存在: {item}")

    patch = RevisionPatch(
        id=make_patch_id(),
        round_number=open_round.round_number,
        roadmap_item=item,
        old_text=normalized_old,
        new_text=normalized_new,
        rationale=(rationale or "").strip(),
    )
    return replace(
        session,
        patches=session.patches + (patch,),
        updated_at=_now(),
    )


def apply_patch(
    session: RevisionSession,
    patch_id: str,
    draft: str,
) -> Tuple[RevisionSession, str]:
    """把补丁应用到稿件，返回 (更新后的会话, 新稿件)。

    Raises
    ------
    CoachError
        补丁不存在、已应用、所属轮次已结束，或原文片段无法唯一定位时抛出。
    """
    patch = next((p for p in session.patches if p.id == patch_id), None)
    if patch is None:
        raise CoachError(f"补丁不存在: {patch_id}")
    if patch.is_applied:
        raise CoachError("补丁已应用，不能重复应用")
    open_round = session.open_round
    if open_round is None:
        raise CoachError("当前没有进行中的修订轮次")
    if patch.round_number != open_round.round_number:
        raise CoachError("补丁所属轮次已结束，不能应用")

    text = draft or ""
    start, end = _locate(text, patch.old_text)
    new_draft = text[:start] + patch.new_text + text[end:]

    applied = replace(patch, applied_at=_now())
    patches = tuple(applied if p.id == patch.id else p for p in session.patches)
    return replace(session, patches=patches, updated_at=_now()), new_draft


def _preview(text: str, limit: int = 24) -> str:
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= limit else one_line[:limit] + "…"


def deterministic_delta(round_patches: Sequence[RevisionPatch]) -> str:
    """由已应用补丁确定性地构建轮次 delta 摘要。"""
    applied = [p for p in round_patches if p.is_applied]
    if not applied:
        return "本轮未产生实质改动。"
    lines = [f"第 {applied[0].round_number} 轮应用 {len(applied)} 处修改："]
    for patch in applied:
        item = patch.roadmap_item or "未关联路线图项"
        lines.append(
            f"· {item}：「{_preview(patch.old_text)}」→「{_preview(patch.new_text)}」"
            f"（{len(patch.old_text)} → {len(patch.new_text)} 字符）"
        )
    return "\n".join(lines)


__all__ = [
    "apply_patch",
    "deterministic_delta",
    "propose_patch",
]
