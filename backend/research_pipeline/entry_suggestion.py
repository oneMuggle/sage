"""入口建议（Mid-Entry）：按项目已有素材推荐起始阶段 + 缺口回填提示。

纯函数（无 IO）：调用方负责探测素材并传入，便于测试与 fail-open。
对标 ARS Mid-Entry Protocol「探测材料 → 找缺口 → 建议回填 → 直接进入」。
"""

from __future__ import annotations

from typing import Iterable, List, Optional

from .models import PIPELINE_STAGE_ORDER, PipelineStage


def build_entry_suggestion(
    project_id: str,
    *,
    initialized: bool = False,
    current_stage: Optional[PipelineStage] = None,
    artifact_kinds: Iterable[str] = (),
    writing_statuses: Iterable[str] = (),
    outline_count: int = 0,
    passport_paper_count: int = 0,
) -> dict:
    """生成入口建议。

    推荐规则（从后往前取第一命中）：
    已有审稿报告 → revision；已有稿件（draft 产物 / 写作会话已汇编）→ pre_integrity；
    写作会话已确认大纲或进行中 / 已有规划大纲 → writing；已有文献池 → planning；
    已有 RQ Brief → literature；否则 ideation。已初始化时推荐 = 当前阶段。
    """
    kinds = set(artifact_kinds)
    statuses = set(writing_statuses)
    has_draft = "draft" in kinds or "assembled" in statuses

    materials: List[dict] = []
    if "review_report" in kinds:
        materials.append(
            {
                "kind": "review_report",
                "label": "已有模拟审稿报告",
                "detail": "可进入修订教练逐步回应审稿意见",
            }
        )
    if has_draft:
        materials.append(
            {
                "kind": "draft",
                "label": "已有论文稿",
                "detail": "写作会话已汇编或已登记稿件产物",
            }
        )
    if outline_count > 0:
        materials.append(
            {
                "kind": "planning_outline",
                "label": f"已有规划大纲（{outline_count} 条）",
                "detail": "",
            }
        )
    if passport_paper_count > 0:
        materials.append(
            {
                "kind": "literature_pool",
                "label": f"已有文献池（{passport_paper_count} 篇）",
                "detail": "",
            }
        )
    if "rq_brief" in kinds:
        materials.append(
            {"kind": "rq_brief", "label": "已有 RQ Brief", "detail": ""}
        )

    if initialized and current_stage is not None:
        recommended = current_stage
    elif "review_report" in kinds:
        recommended = PipelineStage.REVISION
    elif has_draft:
        recommended = PipelineStage.PRE_INTEGRITY
    elif "outlined" in statuses or "writing" in statuses or outline_count > 0:
        recommended = PipelineStage.WRITING
    elif passport_paper_count > 0:
        recommended = PipelineStage.PLANNING
    elif "rq_brief" in kinds:
        recommended = PipelineStage.LITERATURE
    else:
        recommended = PipelineStage.IDEATION

    gaps: List[dict] = []
    idx = PIPELINE_STAGE_ORDER.index(recommended)
    if (
        idx >= PIPELINE_STAGE_ORDER.index(PipelineStage.WRITING)
        and passport_paper_count <= 0
    ):
        gaps.append(
            {
                "code": "missing_literature_pool",
                "message": "未检测到文献池（护照）——写作引用接地可能缺失，可回填文献调研",
                "backfill_stage": "literature",
            }
        )
    if (
        idx >= PIPELINE_STAGE_ORDER.index(PipelineStage.PRE_INTEGRITY)
        and not has_draft
    ):
        gaps.append(
            {
                "code": "missing_draft",
                "message": "未检测到稿件——可在写作/自检阶段导入已有稿件",
                "backfill_stage": "writing",
            }
        )
    return {
        "project_id": project_id,
        "initialized": initialized,
        "recommended_stage": recommended.value,
        "materials": materials,
        "gaps": gaps,
    }


__all__ = ["build_entry_suggestion"]
