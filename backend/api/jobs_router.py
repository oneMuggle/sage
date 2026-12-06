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
    stalled: bool = Query(
        default=False, description="只返回进度式卡死的运行中作业"
    ),
) -> Dict[str, Any]:
    """列出后台作业快照（运行中 + 最近终态）。"""
    registry = get_job_registry()
    snapshots = registry.list_jobs(owner)
    if stalled:
        snapshots = [snapshot for snapshot in snapshots if snapshot.stalled]
    items = [snapshot.to_dict() for snapshot in snapshots]
    return {"jobs": items}


@router.get("/jobs/{job_id}/output")
def job_output(
    job_id: str,
    lines: int = Query(default=50, ge=1, le=200, description="返回的最新行数"),
    offset: Optional[int] = Query(
        default=None,
        ge=0,
        description="按字节偏移增量读取输出文件；省略则返回内存环尾部",
    ),
    max_bytes: int = Query(
        default=65536, ge=1, le=1_048_576, description="单次读取的最大字节数"
    ),
) -> Dict[str, Any]:
    """读取后台作业输出（只读诊断）。

    - 不传 ``offset``：返回内存输出环的最新 ``lines`` 行（向后兼容）；
    - 传 ``offset``：从输出文件按字节偏移续读，返回 ``next_offset``，
      调用方可凭它持续增量拉取（``eof=True`` 表示已追上）。
    """
    registry = get_job_registry()
    snapshot = registry.get(job_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="job not found")
    if offset is not None:
        result = registry.read_output(
            job_id, offset=int(offset), max_bytes=int(max_bytes)
        )
        return {
            "job_id": job_id,
            "status": snapshot.status.value,
            "lines": result["lines"],
            "next_offset": result["next_offset"],
            "lossy": result["lossy"],
            "eof": result["eof"],
        }
    return {
        "job_id": job_id,
        "status": snapshot.status.value,
        "lines": registry.output_tail(job_id, lines),
        "next_offset": snapshot.output_offset,
        "lossy": snapshot.output_lossy,
        "eof": True,
    }


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> Dict[str, Any]:
    """请求取消后台作业（任务中心动作）。

    作业不存在或已终态返回 404；成功返回 ``{"cancelled": true}``。
    """
    registry = get_job_registry()
    if not registry.cancel(job_id):
        raise HTTPException(status_code=404, detail="job not found or already finished")
    return {"cancelled": True}
