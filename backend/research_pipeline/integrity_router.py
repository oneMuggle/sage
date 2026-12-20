"""完整性检查的响应 DTO、报告存储与人工裁定（override）子路由。

拆出独立模块是出于架构棘轮（``router.py`` 已接近 800 行上限）：
- 响应 DTO 与 ``to_integrity_response``（路由与子路由共用）；
- ``IntegrityReportStore``：按 ``report_id`` 暂存最近报告（进程内存，供 override 回存）；
- ``record_integrity_artifact``：把审计摘要登记为 ``integrity_report`` 产物，
  供过程记录聚合「失败模式审计日志」；
- ``POST /{project_id}/integrity-check/override``：逐模式人工裁定
  （``fix`` / ``override_with_reason`` / ``accept_insufficient``）。

裁定语义见 ``integrity_modes.apply_override``：SUSPECTED / INSUFFICIENT_EVIDENCE
阻塞项默认不视为通过，需逐条 override（理由非空，留档）或修复后重跑得到 PASS。
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Callable, List, Optional, Tuple

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.orchestration._lazy_lock import LazyLock

from .artifacts import ArtifactStore
from .handoff import validate_stage_kind
from .integrity_modes import (
    IntegrityModesReport,
    ModeCheckResult,
    apply_override,
)

logger = logging.getLogger(__name__)

#: 报告存储上限（进程内存，超出按最旧淘汰）。
MAX_STORED_REPORTS = 200

#: 人工裁定理由最大长度（防超长文本写入产物/过程记录）。
MAX_OVERRIDE_REASON_CHARS = 2000

#: 可在产物链登记的完整性阶段（与 handoff 白名单一致）。
_INTEGRITY_STAGES = ("pre_integrity", "post_integrity")


class GroundingDTO(BaseModel):
    checked: bool
    paper_count: int
    unknown_keys: List[str] = Field(default_factory=list)


class ModeVerdictDTO(BaseModel):
    mode: str
    verdict: str
    reasoning: str
    checked_at: str


class OverrideDTO(BaseModel):
    mode: str
    action: str
    reason: str
    decided_at: str


class IntegrityCheckResponse(BaseModel):
    passed: bool
    has_suspected: bool
    failure_count: int
    suspected_count: int
    results: List[ModeVerdictDTO] = Field(default_factory=list)
    grounding: Optional[GroundingDTO] = None
    report_id: str = ""
    strict: bool = False
    pending_count: int = 0
    insufficient_count: int = 0
    overrides: List[OverrideDTO] = Field(default_factory=list)


class OverrideRequest(BaseModel):
    """人工裁定请求（对某份已存报告追加一条处置）。"""

    report_id: str
    mode: str
    action: str
    reason: str = Field(default="", max_length=MAX_OVERRIDE_REASON_CHARS)


class IntegrityReportStore:
    """按 report_id 暂存完整性报告（进程内存，本机单用户场景）。

    每条记录带归属 ``project_id``：override 端点据此拒绝跨项目修改报告。
    ``apply_override`` 在锁内完成 read-modify-write，并发裁定不会互相覆盖。
    """

    def __init__(self, max_entries: int = MAX_STORED_REPORTS) -> None:
        self._reports: OrderedDict[str, Tuple[str, IntegrityModesReport]] = (
            OrderedDict()
        )
        self._max_entries = max_entries
        self._lock = LazyLock()

    async def save(
        self, report: IntegrityModesReport, project_id: str = ""
    ) -> IntegrityModesReport:
        if not report.report_id:
            return report
        async with self._lock:
            self._reports[report.report_id] = (project_id, report)
            self._reports.move_to_end(report.report_id)
            while len(self._reports) > self._max_entries:
                self._reports.popitem(last=False)
        return report

    async def get(self, report_id: str) -> Optional[IntegrityModesReport]:
        async with self._lock:
            entry = self._reports.get(report_id)
            return entry[1] if entry else None

    async def apply_override(
        self,
        report_id: str,
        project_id: str,
        mode: str,
        action: str,
        reason: str = "",
    ) -> IntegrityModesReport:
        """原子 read-modify-write：归属校验 + 追加裁定 + 回存（单锁内完成）。

        Raises
        ------
        LookupError
            报告不存在，或不属于 ``project_id``（防跨项目修改）。
        ValueError
            裁定本身非法（见 ``integrity_modes.apply_override``）。
        """
        async with self._lock:
            entry = self._reports.get(report_id)
            if entry is None:
                raise LookupError(f"完整性报告不存在或已过期: {report_id}")
            owner, report = entry
            if owner and owner != project_id:
                raise LookupError(f"完整性报告不存在或不属于该项目: {report_id}")
            updated = apply_override(report, mode, action, reason)
            self._reports[report_id] = (owner, updated)
            return updated


async def record_integrity_artifact(
    artifact_store: ArtifactStore,
    project_id: str,
    report: IntegrityModesReport,
) -> None:
    """把报告审计摘要登记为 ``integrity_report`` 产物（失败不阻断检查）。"""
    stage = report.stage if report.stage in _INTEGRITY_STAGES else ""
    if not stage:
        return
    try:
        validate_stage_kind(stage, "integrity_report")
        await artifact_store.record(
            project_id=project_id,
            stage=stage,
            kind="integrity_report",
            path=None,
            sha256=None,
            metadata=report.audit_summary(),
        )
    except Exception as exc:  # noqa: BLE001 — 留档失败不影响检查结果
        logger.warning("登记完整性审计产物失败: %s", exc)


def to_integrity_response(report: IntegrityModesReport) -> IntegrityCheckResponse:
    grounding: Optional[GroundingDTO] = None
    if report.grounding:
        grounding = GroundingDTO(
            checked=bool(report.grounding.get("checked")),
            paper_count=int(report.grounding.get("paper_count") or 0),
            unknown_keys=[
                str(key) for key in report.grounding.get("unknown_keys") or []
            ],
        )
    return IntegrityCheckResponse(
        passed=report.passed,
        has_suspected=report.has_suspected,
        failure_count=len(report.failures),
        suspected_count=len(report.suspected),
        results=[_mode_verdict_dto(r) for r in report.results],
        grounding=grounding,
        report_id=report.report_id,
        strict=report.strict,
        pending_count=len(report.pending_items),
        insufficient_count=len(report.insufficient),
        overrides=[
            OverrideDTO(
                mode=override.mode.value,
                action=override.action.value,
                reason=override.reason,
                decided_at=override.decided_at.isoformat(),
            )
            for override in report.overrides
        ],
    )


def _mode_verdict_dto(result: ModeCheckResult) -> ModeVerdictDTO:
    data = result.to_dict()
    # 前端 ModeVerdictValue 为全大写（PASS/FAIL/...）；统一在此转换。
    return ModeVerdictDTO(
        mode=data["mode"],
        verdict=str(data["verdict"]).upper(),
        reasoning=data["reasoning"],
        checked_at=data["checked_at"],
    )


def create_integrity_override_router(
    report_store: IntegrityReportStore,
    artifact_store_getter: Callable[[], ArtifactStore],
) -> APIRouter:
    """创建人工裁定子路由（prefix 由主路由决定，含 ``{project_id}`` 路径段）。"""
    router = APIRouter(tags=["research-pipeline"])

    @router.post(
        "/{project_id}/integrity-check/override",
        response_model=IntegrityCheckResponse,
    )
    async def integrity_override(project_id: str, body: OverrideRequest):
        try:
            updated = await report_store.apply_override(
                body.report_id, project_id, body.mode, body.action, body.reason
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await record_integrity_artifact(artifact_store_getter(), project_id, updated)
        return to_integrity_response(updated)

    return router


__all__ = [
    "MAX_OVERRIDE_REASON_CHARS",
    "GroundingDTO",
    "IntegrityCheckResponse",
    "IntegrityReportStore",
    "ModeVerdictDTO",
    "OverrideDTO",
    "OverrideRequest",
    "create_integrity_override_router",
    "record_integrity_artifact",
    "to_integrity_response",
]
