"""阶段产物链的 handoff 合同：阶段 → 允许的产物 kind 白名单。

产物链让「每阶段产出了什么」可追溯：构思 RQ Brief、文献 run/护照、
写作大纲/草稿、完整性报告、审稿报告、修订增量、导出成品。写入产物时
必须通过 :func:`validate_stage_kind`，防止跨阶段串产物。
"""

from __future__ import annotations

from typing import Dict, FrozenSet

from .models import PipelineStage

#: 阶段 → 该阶段允许登记的产物 kind。
HANDOFF_KINDS: Dict[PipelineStage, FrozenSet[str]] = {
    PipelineStage.IDEATION: frozenset({"rq_brief"}),
    PipelineStage.LITERATURE: frozenset({"literature_run", "passport"}),
    PipelineStage.PLANNING: frozenset({"outline"}),
    PipelineStage.WRITING: frozenset({"draft"}),
    PipelineStage.PRE_INTEGRITY: frozenset({"integrity_report"}),
    PipelineStage.REVIEW: frozenset({"review_report"}),
    PipelineStage.REVISION: frozenset({"revision_delta"}),
    PipelineStage.POST_INTEGRITY: frozenset({"integrity_report"}),
    PipelineStage.FINALIZE: frozenset({"export", "process_record", "presentation"}),
}


def validate_stage_kind(stage: str, kind: str) -> PipelineStage:
    """校验 ``stage`` 合法且允许产物 ``kind``；返回解析后的阶段枚举。"""
    try:
        parsed = PipelineStage(stage)
    except ValueError as exc:
        raise ValueError(f"未知流水线阶段: {stage}") from exc
    allowed = HANDOFF_KINDS.get(parsed, frozenset())
    if kind not in allowed:
        raise ValueError(
            f"阶段 {parsed.value} 不允许产物 kind={kind}，"
            f"合法: {sorted(allowed)}"
        )
    return parsed


__all__ = ["HANDOFF_KINDS", "validate_stage_kind"]
