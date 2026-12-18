"""过程记录端点（GET/POST ``/{project_id}/process-record``）。

单独成文件是出于架构棘轮（主 router 贴近 800 行上限），由
``create_research_pipeline_router`` 以子路由形式挂载。
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .process_record import (
    ReflectionParseError,
    build_process_record,
    generate_reflection,
    render_process_record_markdown,
)


class ProcessRecordRequest(BaseModel):
    with_reflection: bool = True


def create_process_record_router(
    state_getter: Callable[[str], Awaitable[Any]],
    artifact_lister: Callable[[str], Awaitable[List[Any]]],
    llm_resolver: Callable[[], Any],
) -> APIRouter:
    """创建过程记录子路由（无额外前缀，随主 router 挂载）。"""
    router = APIRouter(tags=["research-pipeline"])

    async def _build(project_id: str) -> Dict[str, Any]:
        state = await state_getter(project_id)
        artifacts = await artifact_lister(project_id)
        return build_process_record(state, artifacts)

    @router.get("/{project_id}/process-record")
    async def get_process_record(project_id: str):
        """确定性过程记录（过程日志 + 修订/审稿轨迹 + Markdown；不含 AI 自省摘要）。"""
        record = await _build(project_id)
        record["markdown"] = render_process_record_markdown(record)
        return record

    @router.post("/{project_id}/process-record")
    async def generate_process_record(
        project_id: str, body: Optional[ProcessRecordRequest] = None
    ):
        """过程记录；``with_reflection`` 默认 true（空 body 同样视为 true）。"""
        record = await _build(project_id)
        with_reflection = True if body is None else body.with_reflection
        if with_reflection:
            llm_call = llm_resolver()
            if llm_call is None:
                raise HTTPException(
                    status_code=503, detail="未配置可用的 LLM 模型"
                )
            try:
                record["reflection"] = await generate_reflection(llm_call, record)
            except ReflectionParseError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            except RuntimeError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
        record["markdown"] = render_process_record_markdown(record)
        return record

    return router


__all__ = [
    "ProcessRecordRequest",
    "create_process_record_router",
]
