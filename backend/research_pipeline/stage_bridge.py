# ruff: noqa: UP006, UP007, UP035, UP045
"""双项目抽象桥接：research_project 6 阶段 ↔ research_pipeline 9 阶段（P2-1 ④）。

``research_project.ResearchPhase``（topic_selection → literature_review →
planning → implementation → writing → output）与
``research_pipeline.PipelineStage``（ideation → literature → planning →
writing → pre_integrity → review → revision → post_integrity → finalize）
此前零映射。本模块给出纯函数映射：

- ``PHASE_TO_STAGES``：6 阶段 → 9 阶段多对一（``implementation`` 无对应
  流水线阶段 → 空元组，显式表达而非默认）；
- ``pipeline_stage_to_phase``：反向单值映射；
- ``project_phase_for_completed``：由已完成流水线阶段集合推当前 6 阶段；
- ``bridge_report``：两个状态的「对齐」报告。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional`` / ``Tuple``）。
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Optional, Tuple

PHASE_ORDER: Tuple[str, ...] = (
    "topic_selection",
    "literature_review",
    "planning",
    "implementation",
    "writing",
    "output",
)

PIPELINE_ORDER: Tuple[str, ...] = (
    "ideation",
    "literature",
    "planning",
    "writing",
    "pre_integrity",
    "review",
    "revision",
    "post_integrity",
    "finalize",
)

PHASE_TO_STAGES: Dict[str, Tuple[str, ...]] = {
    "topic_selection": ("ideation",),
    "literature_review": ("literature",),
    "planning": ("planning",),
    "implementation": (),
    "writing": (
        "writing",
        "pre_integrity",
        "review",
        "revision",
        "post_integrity",
    ),
    "output": ("finalize",),
}

STAGE_TO_PHASE: Dict[str, str] = {
    stage: phase
    for phase, stages in PHASE_TO_STAGES.items()
    for stage in stages
}


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def pipeline_stage_to_phase(stage: Any) -> Optional[str]:
    """流水线阶段 → 对应 6 阶段名；未知阶段返回 None。"""
    return STAGE_TO_PHASE.get(_norm(stage))


def project_phase_for_completed(completed_stages: Iterable[Any]) -> str:
    """由已完成/已满足的流水线阶段集合推当前 6 阶段（取最远的已完成阶段）。

    集合为空或无任何可映射阶段 → ``"topic_selection"``。
    """
    done = {_norm(stage) for stage in completed_stages or ()}
    current = "topic_selection"
    for stage in PIPELINE_ORDER:
        if stage in done and stage in STAGE_TO_PHASE:
            current = STAGE_TO_PHASE[stage]
    return current


def bridge_report(
    project_phase: Any,
    pipeline_stage: Optional[Any] = None,
) -> Dict[str, Any]:
    """对齐报告：project 6 阶段与 pipeline 阶段是否指向同一工作块。

    返回 ``{project_phase, pipeline_stage, mapped_phase, aligned,
    covered_stages}``；未知 project_phase 规范化为空串并记 ``known=False``。
    """
    phase = _norm(project_phase)
    known = phase in PHASE_TO_STAGES
    stage = _norm(pipeline_stage) if pipeline_stage is not None else None
    mapped = pipeline_stage_to_phase(stage) if stage else None
    return {
        "project_phase": phase,
        "pipeline_stage": stage,
        "mapped_phase": mapped,
        "aligned": bool(known and mapped is not None and mapped == phase),
        "covered_stages": list(PHASE_TO_STAGES.get(phase, ())),
        "known": known,
    }


__all__ = [
    "PHASE_ORDER",
    "PHASE_TO_STAGES",
    "PIPELINE_ORDER",
    "STAGE_TO_PHASE",
    "bridge_report",
    "pipeline_stage_to_phase",
    "project_phase_for_completed",
]
