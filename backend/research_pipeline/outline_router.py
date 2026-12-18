"""规划大纲持久化端点（GET/PUT ``/{project_id}/planning-outline``）。

单独成文件是出于架构棘轮（主 router 已接近 800 行上限），由
``create_research_pipeline_router`` 以子路由形式挂载。
"""

from __future__ import annotations

from typing import Any, Callable, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .outline_store import normalize_outline_items


class SavePlanningOutlineRequest(BaseModel):
    #: 原始条目直接交给 normalize_outline_items 做严格校验（避免 Pydantic
    #: 宽松转换把 bool / 数字字符串 / 浮点 level 静默折算成 int）。
    items: List[Any]


class PlanningOutlineItemView(BaseModel):
    id: str
    title: str
    level: int


class PlanningOutlineResponse(BaseModel):
    project_id: str
    items: List[PlanningOutlineItemView]
    updated_at: Optional[str] = None


def create_planning_outline_router(
    outline_store_getter: Callable[[], Any],
) -> APIRouter:
    """创建规划大纲子路由（无额外前缀，随主 router 挂载）。"""
    router = APIRouter(tags=["research-pipeline"])

    @router.get(
        "/{project_id}/planning-outline",
        response_model=PlanningOutlineResponse,
    )
    def get_planning_outline(project_id: str):
        record = outline_store_getter().get(project_id)
        if not record:
            return PlanningOutlineResponse(
                project_id=project_id, items=[], updated_at=None
            )
        items = record.get("items") or []
        return PlanningOutlineResponse(
            project_id=project_id,
            items=[PlanningOutlineItemView(**item) for item in items],
            updated_at=record.get("updated_at"),
        )

    @router.put(
        "/{project_id}/planning-outline",
        response_model=PlanningOutlineResponse,
    )
    def save_planning_outline(project_id: str, body: SavePlanningOutlineRequest):
        try:
            items = normalize_outline_items(body.items)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        updated_at = outline_store_getter().save(project_id, items)
        return PlanningOutlineResponse(
            project_id=project_id,
            items=[PlanningOutlineItemView(**item) for item in items],
            updated_at=updated_at,
        )

    return router


__all__ = [
    "PlanningOutlineItemView",
    "PlanningOutlineResponse",
    "SavePlanningOutlineRequest",
    "create_planning_outline_router",
]
