"""P2-T 持久化协作任务板 API（任务板快照 + 有界自动续跑入口）。

从 ``orch_routes`` 拆出（保持单文件 < 800 行棘轮）；路由前缀一致，由
``orch_routes.router`` include 后随 legacy_router 挂载：

- ``GET /orch/runs/{run_id}/board``：任务板快照（状态 / claim /
  resume_attempts / counts / max_resume_attempts / resume_prompt）；
- ``POST /orch/runs/{run_id}/auto-resume``：仅当任务板存在
  ``resume_attempts > 0`` 的未完成任务（lane_recovery 有界自动续跑已记账）
  时复用 rerun-failed 生成 plan_override；否则 409。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.data.database import make_with_db_lock
from backend.data.orch_run_repo import OrchRunRepository
from backend.orchestration.task_board import TaskBoard

router = APIRouter(tags=["orchestration-runs"])
with_db_lock = make_with_db_lock(globals())


class TaskBoardTaskItem(BaseModel):
    task_id: str
    agent_id: str
    goal: str
    status: str
    error: Optional[str] = None
    retry_count: int = 0
    claim_owner: Optional[str] = None
    claimed_at: Optional[int] = None
    claim_expires_at: Optional[int] = None
    resume_attempts: int = 0
    started_at: Optional[int] = None
    finished_at: Optional[int] = None


class TaskBoardSnapshotResponse(BaseModel):
    run_id: str
    run_status: Optional[str] = None
    max_resume_attempts: int
    resume_prompt: str
    counts: Dict[str, int]
    tasks: List[TaskBoardTaskItem]


class AutoResumeResponse(BaseModel):
    session_id: Optional[str] = None
    goal: str
    plan_override: List[Dict[str, Any]]
    auto_resume: bool = True


@router.get("/runs/{run_id}/board", response_model=TaskBoardSnapshotResponse)
@with_db_lock
def get_task_board(run_id: str) -> TaskBoardSnapshotResponse:
    """持久化协作任务板快照（claim / resume_attempts / counts）。"""
    run = OrchRunRepository().get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    snap = TaskBoard().snapshot(run_id)
    return TaskBoardSnapshotResponse(
        run_id=run_id,
        run_status=run.status,
        max_resume_attempts=int(snap["max_resume_attempts"]),
        resume_prompt=str(snap["resume_prompt"]),
        counts=dict(snap["counts"]),
        tasks=[TaskBoardTaskItem(**item) for item in snap["tasks"]],
    )


@router.post("/runs/{run_id}/auto-resume", response_model=AutoResumeResponse)
@with_db_lock
def auto_resume_run(run_id: str) -> AutoResumeResponse:
    """有界自动续跑入口：领取 lane_recovery 已记账的续跑任务（复用 rerun-failed）。"""
    run = OrchRunRepository().get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.status == "running":
        raise HTTPException(status_code=409, detail="run still running")
    snap = TaskBoard().snapshot(run_id)
    eligible = [
        t
        for t in snap["tasks"]
        if int(t.get("resume_attempts") or 0) > 0 and t.get("status") != "done"
    ]
    if not eligible:
        raise HTTPException(
            status_code=409, detail="no auto-resume pending tasks"
        )
    from backend.api.orch_routes import rerun_failed

    resp = rerun_failed(run_id, None)
    return AutoResumeResponse(
        session_id=resp.session_id,
        goal=resp.goal,
        plan_override=resp.plan_override,
        auto_resume=True,
    )
