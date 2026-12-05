"""后台作业查询路由（GET /api/v1/jobs）。

JobRegistry 是进程内注册表，此前只有内部调用可访问；本路由把它暴露成
只读快照，供前端任务中心 / 诊断使用。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query

from backend.services.job_registry import get_job_registry

router = APIRouter()


@router.get("/jobs")
def list_jobs(
    owner: Optional[str] = Query(
        default=None, description="按 owner（会话 ID）过滤；省略返回全部"
    ),
) -> Dict[str, Any]:
    """列出后台作业快照（运行中 + 最近终态）。"""
    registry = get_job_registry()
    items = [snapshot.to_dict() for snapshot in registry.list_jobs(owner)]
    return {"jobs": items}


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> Dict[str, Any]:
    """请求取消后台作业（任务中心动作）。

    作业不存在或已终态返回 404；成功返回 ``{"cancelled": true}``。
    """
    registry = get_job_registry()
    if not registry.cancel(job_id):
        raise HTTPException(status_code=404, detail="job not found or already finished")
    return {"cancelled": True}
