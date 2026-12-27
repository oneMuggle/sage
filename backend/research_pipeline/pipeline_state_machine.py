"""科研流水线状态机：阶段转换验证与推进。

合法转换规则：
- 默认顺序前进一格（IDEATION → LITERATURE → ... → FINALIZE）
- PRE_INTEGRITY FAIL → 回退 WRITING（修改后可重新进入完整性检查）
- REVIEW Accept → FINALIZE（跳过修订）
- REVIEW Minor/Major → REVISION
- REVISION → POST_INTEGRITY（重审路径：REVISION → REVIEW，受 max_revision_rounds 上限约束）
- POST_INTEGRITY FAIL → REVISION（修改后重新进入终稿检查）
"""

from __future__ import annotations

from typing import Dict, FrozenSet, Optional

from .models import PIPELINE_STAGE_ORDER, PipelineStage


class InvalidPipelineTransition(Exception):  # noqa: N818
    """阶段转换不合法时抛出。"""


VALID_TRANSITIONS: Dict[PipelineStage, FrozenSet[PipelineStage]] = {
    PipelineStage.IDEATION: frozenset({PipelineStage.LITERATURE}),
    PipelineStage.LITERATURE: frozenset({PipelineStage.PLANNING}),
    PipelineStage.PLANNING: frozenset({PipelineStage.WRITING}),
    PipelineStage.WRITING: frozenset({PipelineStage.PRE_INTEGRITY}),
    PipelineStage.PRE_INTEGRITY: frozenset({
        PipelineStage.REVIEW,     # PASS → 进入审稿
        PipelineStage.WRITING,    # FAIL → 回退写作
    }),
    PipelineStage.REVIEW: frozenset({
        PipelineStage.REVISION,   # Minor/Major → 修订
        PipelineStage.FINALIZE,   # Accept → 终稿
    }),
    PipelineStage.REVISION: frozenset({
        PipelineStage.POST_INTEGRITY,  # 修订完成 → 终稿完整性检查
        PipelineStage.REVIEW,          # 重审（最多 1 次，由 revision_round 控制）
    }),
    PipelineStage.POST_INTEGRITY: frozenset({
        PipelineStage.FINALIZE,   # PASS → 导出
        PipelineStage.REVISION,   # FAIL → 回退修订
    }),
    PipelineStage.FINALIZE: frozenset(),  # 终态，无出边
}

MAX_REVISION_ROUNDS = 2  # 默认上限：2 轮修订（1 初修 + 1 重审修订）；流水线级可配
MIN_REVISION_ROUNDS = 1
MAX_REVISION_ROUNDS_CEILING = 5  # max_revision_rounds 可配上限


def validate_transition(
    current: PipelineStage,
    target: PipelineStage,
    revision_round: int = 0,
    max_revision_rounds: int = MAX_REVISION_ROUNDS,
) -> None:
    """验证阶段转换是否合法。

    Parameters
    ----------
    current
        当前阶段。
    target
        目标阶段。
    revision_round
        当前修订轮次（0 = 尚未修订）。REVISION → REVIEW 仅在
        revision_round < max_revision_rounds 时合法。
    max_revision_rounds
        修订轮次上限（流水线级可配，默认 ``MAX_REVISION_ROUNDS``）。

    Raises
    ------
    InvalidPipelineTransition
        转换不合法时抛出。
    """
    allowed = VALID_TRANSITIONS.get(current)
    if allowed is None:
        raise InvalidPipelineTransition(f"未知阶段: {current.value}")
    if target not in allowed:
        raise InvalidPipelineTransition(
            f"不允许从 {current.value} 跳到 {target.value}，"
            f"合法下一阶段: {[s.value for s in allowed] or '无（终态）'}"
        )
    if (
        current == PipelineStage.REVISION
        and target == PipelineStage.REVIEW
        and revision_round >= max_revision_rounds
    ):
        raise InvalidPipelineTransition(
            f"已达最大修订轮次 {max_revision_rounds}，不允许再次重审"
        )


def get_next_stage(
    current: PipelineStage,
    decision: Optional[str] = None,
    integrity_passed: Optional[bool] = None,
) -> PipelineStage:
    """根据阶段和决策推断下一阶段（无需手动指定 target）。

    Parameters
    ----------
    current
        当前阶段。
    decision
        REVIEW 阶段的用户决策：``"accept"`` / ``"minor"`` / ``"major"`` / ``"reject"``。
    integrity_passed
        PRE_INTEGRITY / POST_INTEGRITY 的检查结果。REVISION 默认 → POST_INTEGRITY
        （重审路径须显式指定 target_stage）。

    Returns
    -------
    PipelineStage
        推断的下一阶段。

    Raises
    ------
    InvalidPipelineTransition
        无法推断时（如缺必要参数）抛出。
    """
    if current == PipelineStage.PRE_INTEGRITY:
        if integrity_passed is None:
            raise InvalidPipelineTransition("PRE_INTEGRITY 需要 integrity_passed 参数")
        return PipelineStage.REVIEW if integrity_passed else PipelineStage.WRITING

    if current == PipelineStage.POST_INTEGRITY:
        if integrity_passed is None:
            raise InvalidPipelineTransition("POST_INTEGRITY 需要 integrity_passed 参数")
        return PipelineStage.FINALIZE if integrity_passed else PipelineStage.REVISION

    if current == PipelineStage.REVIEW:
        if decision is None:
            raise InvalidPipelineTransition("REVIEW 需要 decision 参数")
        decision_lower = decision.lower()
        if decision_lower == "accept":
            return PipelineStage.FINALIZE
        if decision_lower in {"minor", "major"}:
            return PipelineStage.REVISION
        if decision_lower == "reject":
            raise InvalidPipelineTransition("REJECT 决策终止流水线，无下一阶段")
        raise InvalidPipelineTransition(f"未知决策: {decision}")

    if current == PipelineStage.REVISION:
        # 默认走终检主路径；重审（→ REVIEW）须显式指定 target_stage
        return PipelineStage.POST_INTEGRITY

    allowed = VALID_TRANSITIONS.get(current, frozenset())
    if len(allowed) == 1:
        return next(iter(allowed))
    raise InvalidPipelineTransition(
        f"阶段 {current.value} 有多个合法下一阶段，需显式指定: {[s.value for s in allowed]}"
    )


def next_sequential_stage(current: PipelineStage) -> Optional[PipelineStage]:
    """返回顺序意义上的下一阶段（不考虑回退/分支）。用于进度显示。"""
    try:
        idx = PIPELINE_STAGE_ORDER.index(current)
    except ValueError:
        return None
    if idx + 1 >= len(PIPELINE_STAGE_ORDER):
        return None
    return PIPELINE_STAGE_ORDER[idx + 1]


__all__ = [
    "MAX_REVISION_ROUNDS",
    "MAX_REVISION_ROUNDS_CEILING",
    "MIN_REVISION_ROUNDS",
    "InvalidPipelineTransition",
    "VALID_TRANSITIONS",
    "get_next_stage",
    "next_sequential_stage",
    "validate_transition",
]
