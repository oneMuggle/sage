"""``orchestration_plans_router`` — 计划修订历史 / markdown 导出端点（M8）。

从 ``orch_routes`` 抽出（该文件已达 800 行架构棘轮上限，新逻辑必须落新模块）。
本 router 不自带 prefix —— 它被 ``orch_routes.router``（prefix ``/orch``）
include 进去，最终路径 ``/api/v1/orch/...`` 与拆分前一致，前端调用方无需改动。

端点：

- ``POST /runs/{run_id}/plan`` — 更新计划（每次写入一条修订历史）
- ``GET  /runs/{run_id}/plan/revisions`` — 读取修订历史
- ``POST /runs/{run_id}/plan/markdown`` — 导出当前计划为 markdown 文件
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
<<<<<<< HEAD
from pydantic import BaseModel, Field

from backend.compat.win7.pydantic_compat import field_validator
=======
from pydantic import BaseModel, Field, field_validator

>>>>>>> origin/main
from backend.data.database import make_with_db_lock
from backend.data.orch_run_repo import OrchRunRepository
from backend.orchestration.plan_revisions import (
    list_plan_revisions,
    record_plan_revision,
    write_plan_markdown,
)

router = APIRouter(tags=["orchestration-plans"])


def with_db_lock(func):
    """把 sync 函数包在全局 ``_SQLITE_LOCK`` 内（与 orch_routes 同实现）。"""
    return make_with_db_lock(globals())(func)


class PlanUpdateRequest(BaseModel):
    plan: List[Dict[str, Any]] = Field()  # ≥1 行守卫
    # 修订通道（2026-10-26）：前端"应用修订"拿到的新 reasoning 随之落库；
    # 为 None 时保留库里原有 reasoning（仅编辑 goal 不应清空规划思路）。
    reasoning: Optional[str] = None
    # A1（2026-12-05）：乐观并发 —— 提供时校验当前 revision，过期修订 409。
    expected_revision: Optional[int] = Field(default=None, ge=0)

    @field_validator("plan")
    @classmethod
    def _require_plan(cls, value: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if not value:
            raise ValueError("plan must contain at least one item")
        return value


@router.post("/runs/{run_id}/plan")
@with_db_lock
def update_plan(run_id: str, body: PlanUpdateRequest) -> Dict[str, Any]:
    """更新未派发 run 的计划，并写入一条修订历史（M8）。"""
    repo = OrchRunRepository()
    run = repo.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.dispatched_at is not None or run.status != "running":
        raise HTTPException(status_code=409, detail="plan locked after dispatch")
    prev: Dict[str, Any] = {}
    try:
        loaded = json.loads(run.plan_json or "{}")
        if isinstance(loaded, dict):
            prev = loaded
    except (json.JSONDecodeError, TypeError):
        prev = {}
    current_revision = 0
    try:
        current_revision = int(prev.get("revision") or 0)
    except (TypeError, ValueError):
        current_revision = 0
    if (
        body.expected_revision is not None
        and body.expected_revision != current_revision
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "plan revision mismatch: expected "
                f"{body.expected_revision}, current {current_revision}"
            ),
        )
    existing_reasoning = ""
    reasoning_v = prev.get("reasoning")
    if isinstance(reasoning_v, str):
        existing_reasoning = reasoning_v
    existing_complexity = None
    complexity_v = prev.get("complexity")
    if isinstance(complexity_v, str) and complexity_v.strip():
        existing_complexity = complexity_v.strip().lower()
    reasoning = body.reasoning if body.reasoning is not None else existing_reasoning
    # M2 (2026-12-26): 依赖图归一 + 严格校验 —— 悬空/自依赖/成环直接 422，
    # 不再静默落库（对照 deepseek-harness assertTaskGraphCandidate /
    # hermes initial_task_state 拒绝 unknown parent）。
    from backend.orchestration.plan_graph import (
        normalize_plan_items,
        validate_plan_graph,
    )

    plan_tasks = normalize_plan_items(body.plan)
    graph_errors = validate_plan_graph(plan_tasks)
    if graph_errors:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_plan_graph",
                "errors": graph_errors,
            },
        )
    # A1（2026-12-05）：基于原 dict 更新（保留 verification/team 等未知字段），
    # revision 自增；旧实现整盘重建会静默丢失 verification。
    new_plan: Dict[str, Any] = dict(prev)
    new_plan["tasks"] = plan_tasks
    new_plan["reasoning"] = reasoning
    # M8（2026-12-04）：门禁依赖 message 级复杂度结论，
    # 修订计划时必须保留原始 ``complexity`` —— 否则用户编辑后门禁失效。
    new_plan["complexity"] = existing_complexity
    new_plan["revision"] = current_revision + 1
    new_plan_json = json.dumps(new_plan, ensure_ascii=False)
    run.plan_json = new_plan_json
    repo.upsert(run)
    record_plan_revision(run_id, new_plan_json, reason=body.reasoning)
    return {
        "ok": True,
        "run_id": run_id,
        "plan": plan_tasks,
        "revision": current_revision + 1,
    }


@router.get("/runs/{run_id}/plan/revisions")
def get_plan_revisions(run_id: str) -> Dict[str, Any]:
    """返回该 run 的全部计划修订（按 revision 升序）。"""
    repo = OrchRunRepository()
    run = repo.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    revisions = list_plan_revisions(run_id)
    return {"run_id": run_id, "revisions": revisions}


@router.post("/runs/{run_id}/plan/markdown")
def export_plan_markdown(run_id: str) -> Dict[str, Any]:
    """把当前计划导出为 ``docs/plans/<run_id>-plan.md``，返回相对路径。"""
    repo = OrchRunRepository()
    run = repo.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    path = write_plan_markdown(run_id, run.plan_json)
    if path is None:
        raise HTTPException(status_code=500, detail="plan markdown export failed")
    return {"ok": True, "run_id": run_id, "path": path}
