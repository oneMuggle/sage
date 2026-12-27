"""流水线灵活性端点（jump / complete）。

单独成文件出于架构棘轮（主 router 接近 800 行上限），由
``create_research_pipeline_router`` 以子路由形式挂载（在 ``/{project_id}``
通配路由之前，与其它子路由一致）。
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .checkpoints import CheckpointError, complete_pipeline, jump_to_stage
from .models import PipelineStage, PipelineState
from .pipeline_state_machine import InvalidPipelineTransition
from .state_dto import to_state_response


class JumpRequest(BaseModel):
    target_stage: str
    reason: Optional[str] = None


def _parse_stage(raw: str) -> PipelineStage:
    try:
        return PipelineStage(raw)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"未知流水线阶段: {raw}"
        ) from exc


def create_pipeline_flex_router(
    store_getter: Callable[[], Any],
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

    return router


__all__ = ["JumpRequest", "create_pipeline_flex_router"]
