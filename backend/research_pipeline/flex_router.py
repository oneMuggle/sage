"""流水线灵活性端点（jump / complete / entry-suggestion）。

单独成文件出于架构棘轮（主 router 接近 800 行上限），由
``create_research_pipeline_router`` 以子路由形式挂载（在 ``/{project_id}``
通配路由之前，与其它子路由一致）。
"""

from __future__ import annotations

from typing import Any, Callable, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .artifacts import passport_corpus
from .checkpoints import (
    CheckpointError,
    complete_pipeline,
    jump_to_stage,
    set_auto_advance,
)
from .entry_suggestion import build_entry_suggestion
from .models import PipelineStage, PipelineState
from .pipeline_state_machine import InvalidPipelineTransition
from .state_dto import to_state_response


class JumpRequest(BaseModel):
    target_stage: str
    reason: Optional[str] = None


class AutoAdvanceRequest(BaseModel):
    enabled: bool


class EntryMaterialDTO(BaseModel):
    kind: str
    label: str
    detail: str = ""


class EntryGapDTO(BaseModel):
    code: str
    message: str
    backfill_stage: Optional[str] = None


class EntrySuggestionResponse(BaseModel):
    project_id: str
    initialized: bool
    recommended_stage: str
    materials: List[EntryMaterialDTO] = Field(default_factory=list)
    gaps: List[EntryGapDTO] = Field(default_factory=list)


def _parse_stage(raw: str) -> PipelineStage:
    try:
        return PipelineStage(raw)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"未知流水线阶段: {raw}"
        ) from exc


def create_pipeline_flex_router(
    store_getter: Callable[[], Any],
    artifact_store_getter: Optional[Callable[[], Any]] = None,
    outline_store_getter: Optional[Callable[[], Any]] = None,
    writing_statuses_lister: Optional[Callable[[str], List[str]]] = None,
) -> APIRouter:
    """创建灵活性子路由（无额外前缀，随主 router 挂载）。"""
    router = APIRouter(tags=["research-pipeline"])

    @router.post("/{project_id}/jump")
    async def jump_endpoint(project_id: str, body: JumpRequest):
        """向前跳转（换入口继续）：中间非强制阶段自动记为已跳过。"""
        target = _parse_stage(body.target_stage)
        store_impl = store_getter()

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise HTTPException(
                    status_code=404, detail=f"流水线未初始化: {project_id}"
                )
            return jump_to_stage(state, target, reason=body.reason)

        try:
            updated = await store_impl.mutate(project_id, _apply)
        except (InvalidPipelineTransition, CheckpointError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return to_state_response(updated)

    @router.post("/{project_id}/complete")
    async def complete_endpoint(project_id: str):
        """阶段性收尾：任意阶段置 completed（幂等；reopen 可重新激活）。"""
        store_impl = store_getter()

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise HTTPException(
                    status_code=404, detail=f"流水线未初始化: {project_id}"
                )
            return complete_pipeline(state)

        updated = await store_impl.mutate(project_id, _apply)
        return to_state_response(updated)

    @router.post("/{project_id}/auto-advance")
    async def auto_advance_endpoint(project_id: str, body: AutoAdvanceRequest):
        """开关信任模式（非强制阶段自动确认；连续 4 次后插回一次显式确认）。"""
        store_impl = store_getter()

        def _apply(state: Optional[PipelineState]) -> PipelineState:
            if state is None:
                raise HTTPException(
                    status_code=404, detail=f"流水线未初始化: {project_id}"
                )
            return set_auto_advance(state, body.enabled)

        updated = await store_impl.mutate(project_id, _apply)
        return to_state_response(updated)

    @router.get(
        "/{project_id}/entry-suggestion",
        response_model=EntrySuggestionResponse,
    )
    async def entry_suggestion_endpoint(project_id: str):
        """按项目已有素材推荐起始阶段（未初始化也可调用；探测 fail-open）。"""
        state = await store_getter().get(project_id)

        artifact_kinds: List[str] = []
        passport_paper_count = 0
        if artifact_store_getter is not None:
            try:
                records = await artifact_store_getter().list(project_id)
                artifact_kinds = [record.kind for record in records]
                papers, _ = await passport_corpus(
                    artifact_store_getter(), project_id
                )
                passport_paper_count = len(papers)
            except Exception:  # noqa: BLE001 — 探测 fail-open，不影响建议返回
                artifact_kinds = []
                passport_paper_count = 0

        outline_count = 0
        if outline_store_getter is not None:
            try:
                record = outline_store_getter().get(project_id)
                if record:
                    outline_count = len(record.get("items") or [])
            except Exception:  # noqa: BLE001 — 探测 fail-open
                outline_count = 0

        writing_statuses: List[str] = []
        if writing_statuses_lister is not None:
            try:
                writing_statuses = list(writing_statuses_lister(project_id))
            except Exception:  # noqa: BLE001 — 探测 fail-open
                writing_statuses = []

        suggestion = build_entry_suggestion(
            project_id,
            initialized=state is not None,
            current_stage=state.current_stage if state else None,
            artifact_kinds=artifact_kinds,
            writing_statuses=writing_statuses,
            outline_count=outline_count,
            passport_paper_count=passport_paper_count,
        )
        return EntrySuggestionResponse(**suggestion)

    return router


__all__ = [
    "AutoAdvanceRequest",
    "EntryGapDTO",
    "EntryMaterialDTO",
    "EntrySuggestionResponse",
    "JumpRequest",
    "create_pipeline_flex_router",
]
