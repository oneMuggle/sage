"""修订教练（revision_coach）。

苏格拉底式修订对话：教练不直接改稿，只提问引导作者自己决定如何回应
审稿意见。硬性上限 2 轮修订，与 ``research_pipeline.MAX_REVISION_ROUNDS`` 同源。
"""

from .coach import (
    CoachError,
    coach_turn,
    complete_round,
    next_round,
    remaining_rounds,
    start_session,
)
from .models import (
    CoachStatus,
    CoachTurn,
    LLMCallable,
    RevisionPatch,
    RevisionRound,
    RevisionSession,
    TurnRole,
    make_session_id,
)
from .patches import apply_patch, propose_patch

__all__ = [
    "LLMCallable",
    "CoachError",
    "CoachStatus",
    "CoachTurn",
    "RevisionPatch",
    "RevisionRound",
    "RevisionSession",
    "TurnRole",
    "apply_patch",
    "complete_round",
    "coach_turn",
    "make_session_id",
    "next_round",
    "propose_patch",
    "remaining_rounds",
    "start_session",
]
