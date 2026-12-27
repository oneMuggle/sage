"""修订教练：苏格拉底式修订对话逻辑。

教练的行为契约：
- **不直接改稿**：不给用户写好的段落或句子，只提问
- **一次聚焦一项**：每轮对话围绕路线图中的一个优先项
- **引用作者原话**：用作者自己的表述确认理解，避免教练替作者做决定
- **轮次上限**：会话级 ``max_rounds``（1–5，默认 ``MAX_REVISION_ROUNDS``）

无 LLM 时降级为确定性的模板提问，保证流程可测、可离线运行。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime, timezone
from typing import List, Optional, Sequence, Tuple

from backend.research_pipeline.pipeline_state_machine import (
    MAX_REVISION_ROUNDS,
    MAX_REVISION_ROUNDS_CEILING,
    MIN_REVISION_ROUNDS,
)

from .models import (
    CoachError,
    CoachStatus,
    CoachTurn,
    LLMCallable,
    RevisionRound,
    RevisionSession,
    TurnRole,
    make_session_id,
)
from .patches import deterministic_delta

logger = logging.getLogger(__name__)


COACH_SYSTEM_PROMPT = (
    "你是学术写作教练，正在陪作者回应审稿意见。你遵循苏格拉底式教练原则：\n"
    "1. 绝不直接给出改写后的段落、句子或具体措辞——那是作者的工作\n"
    "2. 通过提问让作者自己发现问题的根源和可行的解法\n"
    "3. 一次只聚焦一个待处理项，问 1-2 个问题，不要一次抛出长清单\n"
    "4. 引用作者自己的话，确认你理解了他们的思路，再推进\n"
    "5. 如果作者的回答偏离了当前待处理项，用提问把他带回主线\n"
    "6. 当作者自己想到了正确方向，认可它并追问如何落到具体改动上\n\n"
    "回复用中文，语气平实，不超过 150 字。"
)

COACH_TURN_PROMPT = (
    f"{COACH_SYSTEM_PROMPT}\n\n"
    "当前修订轮次：第 {round_number} 轮\n"
    "待处理路线图：\n{roadmap}\n\n"
    "最近对话：\n{conversation}\n\n"
    "作者刚才说：{user_message}\n\n"
    "请以教练身份回应（只提问，不给改写后的文本）："
)

COACH_OPENING_PROMPT = (
    f"{COACH_SYSTEM_PROMPT}\n\n"
    "当前修订轮次：第 {round_number} 轮\n"
    "待处理路线图：\n{roadmap}\n\n"
    "请开场：用一个问题引导作者开始处理优先级最高的那一项（只提问）："
)

DELTA_PROMPT = (
    "总结本轮修订中作者实际做出的改动，不要复述对话。\n"
    "只输出 1-3 句中文摘要，说明改了什么、为什么改。若本轮没有实际改动，"
    "直接说明「本轮未产生实质改动」。\n\n"
    "路线图：\n{roadmap}\n\n"
    "本轮对话：\n{conversation}"
)

DEFAULT_OPENING = (
    "我们从优先级最高的一项开始。审稿意见要求：{item}。"
    "在你动手改之前，先说说：你目前的方案里，这一条具体卡在哪个环节？"
)

DEFAULT_FOLLOWUP = (
    "先停一下——你刚才提到的做法，具体落到论文里会是哪一处改动？"
    "你说清楚改哪里，我们再判断这个改动是否真的回应了审稿人的质疑。"
)

DEFAULT_DELTA = "本轮未产生实质改动。"


def _now() -> datetime:
    return datetime.now(timezone.utc)  # noqa: UP017


def _format_roadmap(roadmap: Sequence[str]) -> str:
    if not roadmap:
        return "（无待处理项）"
    return "\n".join(f"{index}. {item}" for index, item in enumerate(roadmap, start=1))


def _format_conversation(turns: Sequence[CoachTurn]) -> str:
    if not turns:
        return "（无）"
    lines = []
    for turn in turns:
        who = "教练" if turn.role == TurnRole.COACH else "作者"
        lines.append(f"{who}: {turn.content}")
    return "\n".join(lines)


async def _ask(prompt: str, llm_call: Optional[LLMCallable]) -> str:
    """调用 LLM；失败或未提供时返回空串（调用方走确定性兜底）。"""
    if llm_call is None:
        return ""
    try:
        raw = await llm_call(prompt)
    except Exception as exc:  # noqa: BLE001
        logger.warning("修订教练 LLM 调用失败: %s", exc)
        return ""
    return (raw or "").strip()


def _append_turn(
    session: RevisionSession,
    role: TurnRole,
    content: str,
) -> RevisionSession:
    turn = CoachTurn(
        role=role,
        content=content,
        turn_number=len(session.turns) + 1,
    )
    return replace(
        session,
        turns=session.turns + (turn,),
        updated_at=_now(),
    )


def _turns_of_round(session: RevisionSession, round_: RevisionRound) -> List[CoachTurn]:
    """取出某一轮内产生的对话（按 turn 区间切分）。"""
    end = round_.end_turn_index
    if end is None:
        end = len(session.turns)
    return list(session.turns[round_.start_turn_index : end])


async def start_session(
    project_id: str,
    paper_title: str = "",
    roadmap: Optional[Sequence[str]] = None,
    llm_call: Optional[LLMCallable] = None,
    max_rounds: int = MAX_REVISION_ROUNDS,
) -> RevisionSession:
    """开启一次修订会话（进入第 1 轮）。

    Parameters
    ----------
    project_id
        项目 ID。
    paper_title
        论文标题。
    roadmap
        来自审稿报告的修订路线图，按优先级排列。
    llm_call
        LLM 调用。缺省时用确定性开场白。
    max_rounds
        轮次上限（1–5，默认 ``MAX_REVISION_ROUNDS``）。
    """
    if not (MIN_REVISION_ROUNDS <= max_rounds <= MAX_REVISION_ROUNDS_CEILING):
        raise CoachError(
            f"max_rounds 必须在 {MIN_REVISION_ROUNDS}–{MAX_REVISION_ROUNDS_CEILING} 之间"
        )
    items: Tuple[str, ...] = tuple(roadmap or ())
    now = _now()
    session = RevisionSession(
        id=make_session_id(),
        project_id=project_id,
        paper_title=paper_title,
        status=CoachStatus.ACTIVE,
        current_round=1,
        max_rounds=max_rounds,
        roadmap=items,
        turns=(),
        rounds=(RevisionRound(round_number=1, started_at=now, start_turn_index=0),),
        created_at=now,
        updated_at=now,
    )

    opening = await _ask(
        COACH_OPENING_PROMPT.format(
            round_number=1,
            roadmap=_format_roadmap(items),
        ),
        llm_call,
    )
    if not opening:
        first_item = items[0] if items else "当前待处理项"
        opening = DEFAULT_OPENING.format(item=first_item)

    return _append_turn(session, TurnRole.COACH, opening)


async def coach_turn(
    session: RevisionSession,
    user_message: str,
    llm_call: Optional[LLMCallable] = None,
) -> RevisionSession:
    """作者发言，教练回应。

    Raises
    ------
    CoachError
        会话已结束（已达轮次上限或已关闭）时抛出。
    """
    if session.status != CoachStatus.ACTIVE:
        raise CoachError(f"会话状态为 {session.status.value}，不接受新回合")
    if session.open_round is None:
        raise CoachError("当前没有进行中的修订轮次")

    with_user = _append_turn(session, TurnRole.USER, user_message)

    reply = await _ask(
        COACH_TURN_PROMPT.format(
            round_number=with_user.current_round,
            roadmap=_format_roadmap(with_user.roadmap),
            conversation=_format_conversation(with_user.turns[-6:]),
            user_message=user_message,
        ),
        llm_call,
    )
    if not reply:
        reply = DEFAULT_FOLLOWUP

    return _append_turn(with_user, TurnRole.COACH, reply)


async def complete_round(
    session: RevisionSession,
    addressed_titles: Optional[Sequence[str]] = None,
    llm_call: Optional[LLMCallable] = None,
) -> RevisionSession:
    """结束当前修订轮次，生成 delta 摘要。

    结束后会话状态为 ``ROUND_COMPLETED``；若本轮已是最后一轮则为
    ``MAX_ROUNDS_REACHED``。

    Raises
    ------
    CoachError
        没有进行中的轮次时抛出。
    """
    open_round = session.open_round
    if open_round is None:
        raise CoachError("当前没有进行中的修订轮次")

    title_list: List[str] = list(addressed_titles or ())
    round_turns = _turns_of_round(session, open_round)
    round_patches = [
        p for p in session.patches if p.round_number == open_round.round_number
    ]
    applied_patches = [p for p in round_patches if p.is_applied]

    if applied_patches:
        # 有真实改动 → 确定性 delta（不调 LLM，不依赖聊天复述），
        # addressed_titles 由已应用补丁的路线图项推导。
        delta = deterministic_delta(round_patches)
        for patch in applied_patches:
            if patch.roadmap_item and patch.roadmap_item not in title_list:
                title_list.append(patch.roadmap_item)
    else:
        delta = await _ask(
            DELTA_PROMPT.format(
                roadmap=_format_roadmap(session.roadmap),
                conversation=_format_conversation(round_turns),
            ),
            llm_call,
        )
        if not delta:
            delta = DEFAULT_DELTA if not title_list else "；".join(title_list)
    titles: Tuple[str, ...] = tuple(title_list)

    now = _now()
    closed_round = replace(
        open_round,
        ended_at=now,
        addressed_titles=titles,
        delta_summary=delta,
        end_turn_index=len(session.turns),
    )
    rounds = tuple(
        closed_round if r.round_number == open_round.round_number else r
        for r in session.rounds
    )

    status = (
        CoachStatus.MAX_ROUNDS_REACHED
        if open_round.round_number >= session.max_rounds
        else CoachStatus.ROUND_COMPLETED
    )

    return replace(session, status=status, rounds=rounds, updated_at=now)


def next_round(session: RevisionSession) -> RevisionSession:
    """开启下一轮修订。

    Raises
    ------
    CoachError
        未处于 ``ROUND_COMPLETED``、或已达轮次上限时抛出。
    """
    if session.status != CoachStatus.ROUND_COMPLETED:
        raise CoachError(f"会话状态为 {session.status.value}，不能开启下一轮")
    if session.current_round >= session.max_rounds:
        raise CoachError(f"已达最大修订轮次 {session.max_rounds}")

    now = _now()
    next_number = session.current_round + 1
    rounds = session.rounds + (
        RevisionRound(
            round_number=next_number,
            started_at=now,
            start_turn_index=len(session.turns),
        ),
    )
    return replace(
        session,
        status=CoachStatus.ACTIVE,
        current_round=next_number,
        rounds=rounds,
        updated_at=now,
    )


def remaining_rounds(session: RevisionSession) -> int:
    """还剩几轮可修订。"""
    return max(0, session.max_rounds - session.current_round)


__all__ = [
    "COACH_OPENING_PROMPT",
    "COACH_SYSTEM_PROMPT",
    "COACH_TURN_PROMPT",
    "CoachError",
    "DEFAULT_DELTA",
    "DEFAULT_FOLLOWUP",
    "DEFAULT_OPENING",
    "DELTA_PROMPT",
    "complete_round",
    "coach_turn",
    "next_round",
    "remaining_rounds",
    "start_session",
]
