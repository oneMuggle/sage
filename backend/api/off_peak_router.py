"""Off-Peak 闲时任务 REST API。

端点:
- POST   /off-peak/            — 创建闲时任务
- GET    /off-peak/            — 列出任务（按 session 过滤）
- GET    /off-peak/{task_id}   — 获取任务详情
- POST   /off-peak/{task_id}/cancel   — 取消任务
- POST   /off-peak/{task_id}/requeue  — 复活失败任务（O12 死信重排）
- DELETE /off-peak/{task_id}   — 删除任务（仅终态）
"""

from __future__ import annotations

import logging
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, Field

from backend.domain.execution_conditions import IdleLevel
from backend.domain.off_peak import (
    ALLOWED_SUBMIT_IDLE_LEVELS,
    OffPeakQueueFullError,
    OffPeakStatus,
)
from backend.services.off_peak_service import get_off_peak_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/off-peak", tags=["off-peak"])


class CreateOffPeakPayload(BaseModel):
    """创建闲时任务请求。"""

    session_id: str
    title: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1)
    idle_level_required: str = Field(default="deep")
    resume_session: bool = False
    max_retries: int = Field(default=3, ge=0, le=10)
    priority: int = Field(default=0, ge=-10, le=10)
    #: 单次执行预算（None = 不限制）。
    max_runtime_seconds: Optional[int] = Field(default=None, ge=1)
    max_tokens: Optional[int] = Field(default=None, ge=1)


class OffPeakTaskResponse(BaseModel):
    """闲时任务响应。"""

    task_id: str
    session_id: str
    title: str
    prompt: str
    status: str
    idle_level_required: str
    created_at: str
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    error: Optional[str] = None
    resume_session: bool
    retry_count: int
    max_retries: int
    priority: int = 0
    next_retry_at: Optional[str] = None
    result_session_id: Optional[str] = None
    claimed_at: Optional[str] = None
    claim_owner: Optional[str] = None
    lease_expires_at: Optional[str] = None
    max_runtime_seconds: Optional[int] = None
    max_tokens: Optional[int] = None
    #: O12：失败分类（``permanent`` / ``dead_letter`` / None）。
    failure_kind: Optional[str] = None
    wait_reason: Optional[str] = None
    queue_position: Optional[int] = None
    next_eligible_at: Optional[str] = None


@router.post("/", status_code=status.HTTP_201_CREATED)
async def create_off_peak_task(
    payload: CreateOffPeakPayload,
) -> OffPeakTaskResponse:
    """创建闲时任务。"""
    service = get_off_peak_service()

    # 闲时任务不接受 idle_level="none"（闲时语义 = 用户空闲时执行）
    if payload.idle_level_required not in ALLOWED_SUBMIT_IDLE_LEVELS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Invalid idle_level: {payload.idle_level_required}. "
                f"Must be one of: {sorted(ALLOWED_SUBMIT_IDLE_LEVELS)}"
            ),
        )
    idle_level = IdleLevel(payload.idle_level_required)

    try:
        task = service.create_task(
            session_id=payload.session_id,
            title=payload.title,
            prompt=payload.prompt,
            idle_level_required=idle_level,
            resume_session=payload.resume_session,
            max_retries=payload.max_retries,
            priority=payload.priority,
            max_runtime_seconds=payload.max_runtime_seconds,
            max_tokens=payload.max_tokens,
            enforce_queue_limit=True,
        )
    except OffPeakQueueFullError as exc:
        raise HTTPException(
            status_code=409,
            detail="闲时任务队列已满（当前会话最多 5 个排队任务）。",
        ) from exc
    return OffPeakTaskResponse(**task.to_dict())


class SubmitOffPeakPayload(BaseModel):
    """简化版创建闲时任务（TEC v2 G3）：面向 LLM / CLI 快速提交。"""

    session_id: str
    title: str = Field(min_length=1, max_length=80)
    prompt: str = Field(min_length=1, max_length=4000)
    idle_level: str = Field(default="deep")
    resume_session: bool = False
    priority: int = Field(default=0, ge=-10, le=10)
    max_runtime_seconds: Optional[int] = Field(default=None, ge=1)
    max_tokens: Optional[int] = Field(default=None, ge=1)


@router.post("/submit", status_code=status.HTTP_201_CREATED)
async def submit_off_peak_task(
    payload: SubmitOffPeakPayload,
) -> dict:
    """简化提交（TEC v2 G3）：只返回 task_id + status，不暴露完整字段。

    与 ``POST /off-peak/`` 的区别：
    - 字段更少（idle_level 而非 idle_level_required）
    - 不返回 prompt 全文（安全）
    - 与 ``EnqueueOffPeakTool`` LLM 工具共享参数校验逻辑
    """
    service = get_off_peak_service()

    # HIGH-4 修正：submit 端点不接受 idle_level="none"（闲时任务不能在用户活跃时立即执行）
    if payload.idle_level not in ALLOWED_SUBMIT_IDLE_LEVELS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Invalid idle_level: {payload.idle_level}. "
                f"Must be one of: {sorted(ALLOWED_SUBMIT_IDLE_LEVELS)}"
            ),
        )
    idle_level = IdleLevel(payload.idle_level)

    # QUEUED 上限检查与创建在同一事务内完成（O4），并发提交不会绕过上限。
    try:
        task = service.create_task(
            session_id=payload.session_id,
            title=payload.title,
            prompt=payload.prompt,
            idle_level_required=idle_level,
            resume_session=payload.resume_session,
            priority=payload.priority,
            max_runtime_seconds=payload.max_runtime_seconds,
            max_tokens=payload.max_tokens,
            enforce_queue_limit=True,
        )
    except OffPeakQueueFullError as exc:
        raise HTTPException(
            status_code=409,
            detail="闲时任务队列已满（当前会话最多 5 个排队任务）。",
        ) from exc
    return {
        "task_id": task.task_id,
        "title": task.title,
        "status": task.status.value,
        "idle_level": payload.idle_level,
        "session_id": task.session_id,
    }


@router.get("/")
async def list_off_peak_tasks(
    session_id: str = Query(..., description="会话 ID"),
    status_filter: Optional[str] = Query(
        None, alias="status", description="状态过滤"
    ),
    limit: int = Query(50, ge=1, le=200),
) -> List[OffPeakTaskResponse]:
    """列出闲时任务。"""
    service = get_off_peak_service()

    status_enum = None
    if status_filter:
        try:
            status_enum = OffPeakStatus(status_filter)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid status: {status_filter}",
            )

    tasks = service.list_tasks(
        session_id=session_id,
        status=status_enum,
        limit=limit,
    )
    return [
        OffPeakTaskResponse(**item)
        for item in service.describe_tasks(tasks)
    ]


@router.get("/all")
async def list_all_off_peak_tasks(
    status_filter: Optional[str] = Query(
        None, alias="status", description="状态过滤"
    ),
    limit: int = Query(50, ge=1, le=200),
) -> dict:
    """跨会话列出闲时任务（任务中心 / 诊断用）。

    prompt 截断到 200 字符，完整内容仍可通过 ``GET /off-peak/{task_id}``
    （需知道 task_id 与归属会话）获取。
    """
    service = get_off_peak_service()

    status_enum = None
    if status_filter:
        try:
            status_enum = OffPeakStatus(status_filter)
        except ValueError:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid status: {status_filter}",
            )

    tasks = service.list_all_tasks(status=status_enum, limit=limit)
    items = []
    for payload in service.describe_tasks(tasks):
        payload["prompt"] = payload["prompt"][:200]
        items.append(payload)
    return {"tasks": items, "count": len(items)}


@router.get("/{task_id}")
async def get_off_peak_task(task_id: str) -> OffPeakTaskResponse:
    """获取任务详情。"""
    service = get_off_peak_service()
    task = service.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return OffPeakTaskResponse(**service.describe_tasks([task])[0])


@router.post("/{task_id}/cancel")
async def cancel_off_peak_task(task_id: str) -> dict:
    """取消任务（QUEUED 或本进程 RUNNING）。"""
    service = get_off_peak_service()
    success = await service.cancel_task_async(task_id)
    if not success:
        raise HTTPException(
            status_code=409,
            detail="Task is not cancellable (queued/running locally) or does not exist",
        )
    return {"task_id": task_id, "status": "cancelled"}


@router.post("/{task_id}/requeue")
async def requeue_off_peak_task(task_id: str) -> dict:
    """复活 FAILED 任务（O12）：重置重试计数与失败分类后重新入队。"""
    service = get_off_peak_service()
    current = service.get_task(task_id)
    if current is None:
        raise HTTPException(status_code=404, detail="Task not found")
    requeued = service.requeue_task(task_id)
    if requeued is None:
        raise HTTPException(
            status_code=409,
            detail="Task is not failed; only failed tasks can be requeued",
        )
    return {"task_id": task_id, "status": requeued.status.value}


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_off_peak_task(task_id: str) -> Response:
    """删除任务（仅终态可删除）。"""
    service = get_off_peak_service()
    success = service.delete_task(task_id)
    if not success:
        raise HTTPException(
            status_code=409,
            detail="Task is not in terminal state or does not exist",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
