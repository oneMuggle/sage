"""
闲时自主目标执行系统 — REST API

端点:
- GET    /goals              — 列出目标
- POST   /goals              — 创建目标
- GET    /goals/{goal_id}    — 获取目标详情
- PUT    /goals/{goal_id}    — 更新目标
- DELETE /goals/{goal_id}    — 删除目标
- POST   /goals/{goal_id}/start               — 启动执行
- POST   /goals/{goal_id}/pause               — 暂停执行
- POST   /goals/{goal_id}/wait                — 显式进入等待（G9）
- DELETE /goals/{goal_id}/wait                — 解除等待（G9）
- POST   /goals/{goal_id}/cancel              — 取消执行
- GET    /goals/{goal_id}/report              — 获取执行报告
- POST   /goals/{goal_id}/generate-checkpoints — LLM 生成检查点
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, Header, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from backend.domain.autonomous_goals import (
    BlockReason,
    Checkpoint,
    ExecutionBudget,
    Goal,
    GoalStatus,
    TimeWindow,
)
from backend.domain.execution_conditions import (
    ConditionType,
    ExecutionCondition,
    TriggerMode,
)
from backend.domain.session_target import BLOCKED_AFTER_CONSECUTIVE_ROUNDS
from backend.services.checkpoint_manager import CheckpointManager
from backend.services.goal_gates import normalize_quality_gates
from backend.services.goal_operation_receipts import (
    GoalOperationError,
    execute_with_receipt_async,
)
from backend.services.goal_service import GoalService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/goals", tags=["autonomous-goals"])

#: G15：幂等回执 header 说明（各 mutation 端点共用同一语义）。
_OPERATION_ID_DESCRIPTION = (
    "G15 幂等回执键：客户端每次 mutation 应生成新 UUID 并在重试时复用；"
    "同键同内容重放直接返回首次结果（24h 窗口）"
)


async def _execute_mutation(
    service: GoalService,
    operation_id: Optional[str],
    goal_id: Optional[str],
    action: str,
    payload: Any,
    executor: Callable[[], Any],
) -> Any:
    """G15：带幂等回执执行 goal mutation，回执拒绝统一映射 HTTP 409。"""
    try:
        return await execute_with_receipt_async(
            service.goal_repo, operation_id, goal_id, action, payload, executor
        )
    except GoalOperationError as err:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=err.to_detail()
        ) from err


# ─── 请求/响应模型 ───────────────────────────────────────────────────


class TimeWindowPayload(BaseModel):
    """时间窗口配置"""

    off_peak_start: str = Field(default="22:00", description="闲时开始 HH:MM")
    off_peak_end: str = Field(default="06:00", description="闲时结束 HH:MM")
    weekends_off_peak: bool = Field(default=True, description="周末全天闲时")
    holidays: List[str] = Field(default_factory=list, description="节假日列表 YYYY-MM-DD")
    min_pricing_tier: str = Field(default="off_peak", description="最低定价等级")
    timezone: str = Field(default="Asia/Shanghai", description="时区")

    class Config:
        extra = "forbid"


class BudgetPayload(BaseModel):
    """执行预算配置"""

    max_rounds: int = Field(default=10, ge=1, le=1000, description="最大轮次")
    max_hours: float = Field(default=8.0, ge=0.1, le=24.0, description="最大执行时间（小时）")
    max_tokens: int = Field(default=1_000_000, ge=1000, description="最大 token 消耗")
    stop_on_failure: bool = Field(default=False, description="失败时立即停止")

    class Config:
        extra = "forbid"


class ExecutionConditionPayload(BaseModel):
    """执行条件配置"""

    type: str = Field(
        description="条件类型: idle / time_window / resource / no_active / manual"
    )
    params: Dict[str, Any] = Field(
        default_factory=dict,
        description='条件参数，如 {"min_idle_minutes": 15}',
    )

    class Config:
        extra = "forbid"


class QualityGatePayload(BaseModel):
    """确定性质量门禁（G8）：每轮在 LLM verifier 前执行，失败反馈注入下一轮"""

    command: str = Field(
        min_length=1, max_length=500, description="shell 命令，如 pytest -q"
    )
    max_attempts: int = Field(
        default=3, ge=1, le=10, description="连续失败多少次后自动阻塞"
    )
    timeout_s: float = Field(
        default=120.0, gt=0, le=600, description="单条门禁超时（秒）"
    )
    description: Optional[str] = Field(
        default=None, max_length=200, description="人类可读说明"
    )

    class Config:
        extra = "forbid"


class CreateGoalIn(BaseModel):
    """创建目标请求"""

    name: str = Field(min_length=1, max_length=200, description="目标名称")
    description: str = Field(min_length=1, max_length=5000, description="目标描述")
    session_id: Optional[str] = Field(default=None, description="关联会话 ID")
    time_window: Optional[TimeWindowPayload] = None
    budget: Optional[BudgetPayload] = None
    auto_generate_checkpoints: bool = Field(
        default=False, description="创建时自动生成检查点"
    )
    trigger_mode: str = Field(
        default="immediate",
        pattern="^(immediate|conditional)$",
        description="触发模式: immediate（立即）/ conditional（条件）",
    )
    execution_conditions: List[ExecutionConditionPayload] = Field(
        default_factory=list,
        description="执行条件列表（trigger_mode=conditional 时使用）",
    )
    quality_gates: List[QualityGatePayload] = Field(
        default_factory=list,
        description="确定性质量门禁（≤5 条，G8）",
    )
    fresh_context: bool = Field(
        default=False,
        description="G14：每轮 prompt 只用不可变目标 + 上一轮结构化交接，不累积历史",
    )

    class Config:
        extra = "forbid"


class UpdateGoalIn(BaseModel):
    """更新目标请求"""

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, min_length=1, max_length=5000)
    time_window: Optional[TimeWindowPayload] = None
    budget: Optional[BudgetPayload] = None
    trigger_mode: Optional[str] = Field(
        default=None,
        pattern="^(immediate|conditional)$",
        description="触发模式: immediate（立即）/ conditional（条件）",
    )
    execution_conditions: Optional[List[ExecutionConditionPayload]] = Field(
        default=None,
        description="执行条件列表（trigger_mode=conditional 时使用）",
    )
    quality_gates: Optional[List[QualityGatePayload]] = Field(
        default=None,
        description="确定性质量门禁（≤5 条，G8）；传空列表即清除",
    )
    status: Optional[str] = Field(
        default=None,
        pattern="^(pending|running|paused|waiting|completed|failed|cancelled|usage_limited)$",
    )
    fresh_context: Optional[bool] = Field(
        default=None,
        description="G14：切换 fresh-context 模式（每轮只带目标 + 上轮交接）",
    )

    class Config:
        extra = "forbid"


class CheckpointOut(BaseModel):
    """检查点输出"""

    id: str
    type: str
    description: str
    file_path: Optional[str] = None
    verification_command: Optional[str] = None
    expected_pattern: Optional[str] = None
    verified: bool = False
    weight: float = Field(
        default=1.0, description="G13：完成度加权聚合权重（非有限值按 1.0）"
    )

    @classmethod
    def from_checkpoint(cls, cp: Checkpoint) -> CheckpointOut:
        return cls(
            id=cp.id,
            type=cp.type.value,
            description=cp.description,
            file_path=cp.file_path,
            verification_command=cp.verification_command,
            expected_pattern=cp.expected_pattern,
            verified=cp.verified,
            weight=cp.weight,
        )


class GoalOut(BaseModel):
    """目标详情输出"""

    id: str
    name: str
    description: str
    status: str
    session_id: Optional[str] = None
    time_window: Dict[str, Any]
    budget: Dict[str, Any]
    checkpoints: List[CheckpointOut]
    current_round: int
    created_at: str
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    total_tokens_used: int
    completion_percentage: float
    degradation_level: str
    last_error: Optional[str] = None
    block_reason: Optional[Dict[str, str]] = Field(
        default=None, description="被阻塞时的原因码与描述"
    )
    trigger_mode: str = Field(default="immediate", description="触发模式")
    execution_conditions: List[Dict[str, Any]] = Field(
        default_factory=list, description="执行条件列表"
    )
    revision: int = Field(default=1, description="写回 CAS 版本")
    boot_id: Optional[str] = Field(default=None, description="执行进程世代")
    status_reason: Optional[Dict[str, str]] = Field(
        default=None, description="PAUSED/BLOCKED 的机器可读原因"
    )
    wait_on: Optional[Dict[str, Any]] = Field(
        default=None, description="WAITING 的等待屏障（kind + 目标 + since）"
    )
    quality_gates: List[Dict[str, Any]] = Field(
        default_factory=list, description="确定性质量门禁（G8）"
    )
    recoverable_at: Optional[str] = Field(
        default=None, description="G12：USAGE_LIMITED 的自动恢复时刻（ISO8601）"
    )
    progress_updated_at: Optional[str] = Field(
        default=None, description="G13：完成度最近一次变化的时刻（ISO8601）"
    )
    fresh_context: bool = Field(
        default=False, description="G14：fresh-context 模式开关"
    )

    @classmethod
    def from_goal(cls, goal: Goal) -> GoalOut:
        return cls(
            id=goal.id,
            name=goal.name,
            description=goal.description,
            status=goal.status.value,
            session_id=goal.session_id,
            time_window=goal.time_window.to_dict(),
            budget=goal.budget.to_dict(),
            checkpoints=[CheckpointOut.from_checkpoint(c) for c in goal.checkpoints],
            current_round=goal.current_round,
            created_at=goal.created_at.isoformat(),
            started_at=goal.started_at.isoformat() if goal.started_at else None,
            completed_at=goal.completed_at.isoformat() if goal.completed_at else None,
            total_tokens_used=goal.total_tokens_used,
            completion_percentage=goal.completion_percentage,
            degradation_level=goal.degradation_level.value,
            last_error=goal.last_error,
            block_reason=goal.block_reason,
            trigger_mode=goal.trigger_mode.value,
            execution_conditions=[c.to_dict() for c in goal.execution_conditions],
            revision=int(goal.revision),
            boot_id=goal.boot_id,
            status_reason=goal.status_reason,
            wait_on=goal.wait_on,
            quality_gates=list(goal.quality_gates or []),
            recoverable_at=(
                goal.recoverable_at.isoformat() if goal.recoverable_at else None
            ),
            progress_updated_at=(
                goal.progress_updated_at.isoformat()
                if goal.progress_updated_at
                else None
            ),
            fresh_context=goal.fresh_context,
        )


class GoalListOut(BaseModel):
    """目标列表输出"""

    items: List[GoalOut]
    total: int
    limit: int
    offset: int


class ExecutionReportOut(BaseModel):
    """执行报告输出"""

    goal_id: str
    goal_name: str
    status: str
    total_rounds: int
    total_tasks: int
    tasks_succeeded: int
    tasks_failed: int
    total_tokens_used: int
    completion_percentage: float
    duration_hours: float
    degradation_level: str
    last_error: Optional[str] = None


class GenerateCheckpointsOut(BaseModel):
    """生成检查点结果"""

    goal_id: str
    generated_count: int
    checkpoints: List[CheckpointOut]


class BlockGoalIn(BaseModel):
    """阻塞目标请求"""

    code: str = Field(min_length=1, max_length=50, description="原因码: no-progress | round-limit | dependency-missing | user-request")
    detail: str = Field(default="", max_length=500, description="人类可读描述")


class WaitGoalIn(BaseModel):
    """显式进入等待（G9）。kind 决定其余字段的必填性，由服务层校验。"""

    kind: str = Field(
        pattern="^(job|session|pid|seconds|delegation)$",
        description="等待屏障类型: job / session / pid / seconds / delegation",
    )
    job_id: Optional[str] = Field(default=None, description="kind=job 时必填")
    session_id: Optional[str] = Field(
        default=None, description="kind=session/delegation 时必填"
    )
    pid: Optional[int] = Field(default=None, description="kind=pid 时必填")
    seconds: Optional[int] = Field(
        default=None, description="kind=seconds 时必填（1..1800）"
    )
    reason: Optional[str] = Field(
        default=None, max_length=500, description="人类可读等待原因"
    )

    class Config:
        extra = "forbid"


class ContinuationStatusOut(BaseModel):
    """会话续跑状态（TEC M1）"""

    goal_id: str
    session_id: Optional[str] = None
    phase: Optional[str] = Field(
        default=None, description="durable 相位: active/paused/blocked/complete"
    )
    armed: bool = Field(default=False, description="进程内是否已授权续跑")
    halted: bool = Field(default=False, description="是否因用户回合让路中")
    inflight: bool = Field(default=False, description="是否有续跑轮次在跑")
    consecutive_blocked: int = 0
    blocked_threshold: int = Field(
        default=BLOCKED_AFTER_CONSECUTIVE_ROUNDS,
        description="连续无推进多少轮后标成 blocked",
    )
    last_continued_at: Optional[str] = None


# ─── 服务工厂 ─────────────────────────────────────────────────────────


def _get_goal_service() -> GoalService:
    """获取 GoalService 实例（可被测试替换）。

    注入进程内 JobRegistry 单例：WAITING 的 job/session/delegation 屏障
    需要查询真实作业状态（未注入时这些等待类型 fail-closed 拒绝进入）。
    """
    from backend.services.job_registry import get_job_registry

    return GoalService(job_registry=get_job_registry())


def _get_checkpoint_manager() -> CheckpointManager:
    """获取 CheckpointManager 实例"""
    return CheckpointManager()


# ─── CRUD 端点 ────────────────────────────────────────────────────────


@router.get("", response_model=GoalListOut)
async def list_goals(
    status_filter: Optional[str] = Query(
        default=None, alias="status", description="按状态过滤"
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> GoalListOut:
    """列出所有目标"""
    service = _get_goal_service()

    status_enum = None
    if status_filter:
        try:
            status_enum = GoalStatus(status_filter)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid status: {status_filter}",
            )

    goals = await service.list_goals(status=status_enum, limit=limit, offset=offset)
    all_goals = await service.list_goals(status=status_enum)

    return GoalListOut(
        items=[GoalOut.from_goal(g) for g in goals],
        total=len(all_goals),
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=GoalOut, status_code=status.HTTP_201_CREATED)
async def create_goal(
    payload: CreateGoalIn,
    operation_id: Optional[str] = Header(
        default=None, alias="X-Operation-Id", description=_OPERATION_ID_DESCRIPTION
    ),
) -> GoalOut:
    """创建新目标"""
    if payload.trigger_mode == "conditional" and not payload.execution_conditions:
        raise HTTPException(
            status_code=422,
            detail=(
                "trigger_mode=conditional requires at least one "
                "execution condition"
            ),
        )
    service = _get_goal_service()

    async def _create() -> Dict[str, Any]:
        time_window = None
        if payload.time_window:
            tw = payload.time_window
            from backend.domain.autonomous_goals import PricingTier

            time_window = TimeWindow(
                off_peak_start=tw.off_peak_start,
                off_peak_end=tw.off_peak_end,
                weekends_off_peak=tw.weekends_off_peak,
                holidays=tw.holidays,
                min_pricing_tier=PricingTier(tw.min_pricing_tier),
                timezone=tw.timezone,
            )

        budget = None
        if payload.budget:
            b = payload.budget
            budget = ExecutionBudget(
                max_rounds=b.max_rounds,
                max_hours=b.max_hours,
                max_tokens=b.max_tokens,
                stop_on_failure=b.stop_on_failure,
            )

        # 转换执行条件
        execution_conditions = []
        for cond_payload in payload.execution_conditions:
            execution_conditions.append(
                ExecutionCondition(
                    type=ConditionType(cond_payload.type),
                    params=cond_payload.params,
                )
            )

        goal = await service.create_goal(
            name=payload.name,
            description=payload.description,
            time_window=time_window,
            budget=budget,
            session_id=payload.session_id,
            trigger_mode=TriggerMode(payload.trigger_mode),
            execution_conditions=execution_conditions,
            quality_gates=normalize_quality_gates(
                [
                    g.model_dump() if hasattr(g, "model_dump") else g.dict()
                    for g in payload.quality_gates
                ]
            ),
            fresh_context=payload.fresh_context,
        )

        # 自动生成检查点
        if payload.auto_generate_checkpoints:
            try:
                from backend.orchestration.llm_factory import (
                    load_llm_config_from_settings,
                )

                llm_config = load_llm_config_from_settings()
                checkpoint_mgr = _get_checkpoint_manager()
                checkpoints = await checkpoint_mgr.generate_checkpoints(
                    goal, llm_config=llm_config
                )
                if checkpoints:
                    goal.checkpoints = checkpoints
                    await service.update_goal(goal)
                    logger.info(
                        f"Auto-generated {len(checkpoints)} checkpoints "
                        f"for goal {goal.id}"
                    )
            except Exception as e:
                logger.warning(f"Auto-generate checkpoints failed: {e}")

        return GoalOut.from_goal(goal).model_dump()

    result = await _execute_mutation(
        service,
        operation_id,
        None,
        "create_goal",
        payload.model_dump(),
        _create,
    )
    return GoalOut(**result)


@router.get("/{goal_id}", response_model=GoalOut)
async def get_goal(goal_id: str) -> GoalOut:
    """获取目标详情"""
    service = _get_goal_service()
    goal = await service.get_goal(goal_id)
    if not goal:
        raise HTTPException(status_code=404, detail="Goal not found")
    return GoalOut.from_goal(goal)


@router.get("/{goal_id}/rounds")
async def list_goal_rounds(goal_id: str, limit: int = 50) -> Dict[str, Any]:
    """轮次账本（v36）：返回 goal_execution_rounds 最近记录（只读）。"""
    service = _get_goal_service()
    goal = await service.get_goal(goal_id)
    if not goal:
        raise HTTPException(status_code=404, detail="Goal not found")
    rows = service.goal_repo.list_execution_rounds(
        goal_id, limit=max(1, min(int(limit), 200))
    )
    return {"goal_id": goal_id, "rounds": rows, "count": len(rows)}


@router.get("/{goal_id}/plan/revisions")
async def list_goal_plan_revisions(
    goal_id: str, limit: int = 50
) -> Dict[str, Any]:
    """目标计划版本（G10）：按 revision 倒序返回计划演进记录（只读）。"""
    service = _get_goal_service()
    goal = await service.get_goal(goal_id)
    if not goal:
        raise HTTPException(status_code=404, detail="Goal not found")
    rows = service.goal_repo.list_plan_revisions(
        goal_id, limit=max(1, min(int(limit), 200))
    )
    return {"goal_id": goal_id, "revisions": rows, "count": len(rows)}


@router.put("/{goal_id}", response_model=GoalOut)
async def update_goal(
    goal_id: str,
    payload: UpdateGoalIn,
    operation_id: Optional[str] = Header(
        default=None, alias="X-Operation-Id", description=_OPERATION_ID_DESCRIPTION
    ),
) -> GoalOut:
    """更新目标"""
    service = _get_goal_service()

    async def _update() -> Dict[str, Any]:
        goal = await service.get_goal(goal_id)
        if not goal:
            raise HTTPException(status_code=404, detail="Goal not found")

        # 更新字段
        if payload.name is not None:
            goal.name = payload.name
        if payload.description is not None:
            goal.description = payload.description
        if payload.status is not None:
            goal.status = GoalStatus(payload.status)
        if payload.time_window is not None:
            tw = payload.time_window
            from backend.domain.autonomous_goals import PricingTier

            goal.time_window = TimeWindow(
                off_peak_start=tw.off_peak_start,
                off_peak_end=tw.off_peak_end,
                weekends_off_peak=tw.weekends_off_peak,
                holidays=tw.holidays,
                min_pricing_tier=PricingTier(tw.min_pricing_tier),
                timezone=tw.timezone,
            )
        if payload.budget is not None:
            b = payload.budget
            goal.budget = ExecutionBudget(
                max_rounds=b.max_rounds,
                max_hours=b.max_hours,
                max_tokens=b.max_tokens,
                stop_on_failure=b.stop_on_failure,
            )
        if payload.trigger_mode is not None:
            goal.trigger_mode = TriggerMode(payload.trigger_mode)
        if payload.execution_conditions is not None:
            goal.execution_conditions = [
                ExecutionCondition(
                    type=ConditionType(cond.type),
                    params=cond.params,
                )
                for cond in payload.execution_conditions
            ]
        if payload.quality_gates is not None:
            goal.quality_gates = normalize_quality_gates(
                [
                    g.model_dump() if hasattr(g, "model_dump") else g.dict()
                    for g in payload.quality_gates
                ]
            )
        if payload.fresh_context is not None:
            goal.fresh_context = payload.fresh_context

        if goal.trigger_mode is TriggerMode.CONDITIONAL and not goal.execution_conditions:
            raise HTTPException(
                status_code=422,
                detail=(
                    "trigger_mode=conditional requires at least one "
                    "execution condition"
                ),
            )

        updated = await service.update_goal(goal)
        return GoalOut.from_goal(updated).model_dump()

    result = await _execute_mutation(
        service,
        operation_id,
        goal_id,
        "update_goal",
        payload.model_dump(),
        _update,
    )
    return GoalOut(**result)


@router.delete("/{goal_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def delete_goal(
    goal_id: str,
    operation_id: Optional[str] = Header(
        default=None, alias="X-Operation-Id", description=_OPERATION_ID_DESCRIPTION
    ),
) -> Response:
    """删除目标"""
    service = _get_goal_service()

    async def _delete() -> None:
        goal = await service.get_goal(goal_id)
        if not goal:
            raise HTTPException(status_code=404, detail="Goal not found")

        if goal.status == GoalStatus.RUNNING:
            raise HTTPException(
                status_code=409, detail="Cannot delete a running goal, cancel it first"
            )

        await service.delete_goal(goal_id)

    await _execute_mutation(
        service, operation_id, goal_id, "delete_goal", None, _delete
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ─── 执行控制端点 ──────────────────────────────────────────────────────


@router.post("/{goal_id}/start", response_model=GoalOut)
async def start_goal(
    goal_id: str,
    operation_id: Optional[str] = Header(
        default=None, alias="X-Operation-Id", description=_OPERATION_ID_DESCRIPTION
    ),
) -> GoalOut:
    """启动目标执行"""
    service = _get_goal_service()

    async def _start() -> Dict[str, Any]:
        goal = await service.start_execution(goal_id)
        return GoalOut.from_goal(goal).model_dump()

    try:
        result = await _execute_mutation(
            service, operation_id, goal_id, "start_goal", None, _start
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return GoalOut(**result)


@router.post("/{goal_id}/pause", response_model=GoalOut)
async def pause_goal(
    goal_id: str,
    operation_id: Optional[str] = Header(
        default=None, alias="X-Operation-Id", description=_OPERATION_ID_DESCRIPTION
    ),
) -> GoalOut:
    """暂停目标执行"""
    service = _get_goal_service()

    async def _pause() -> Dict[str, Any]:
        goal = await service.pause_execution(goal_id)
        return GoalOut.from_goal(goal).model_dump()

    try:
        result = await _execute_mutation(
            service, operation_id, goal_id, "pause_goal", None, _pause
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return GoalOut(**result)


@router.post("/{goal_id}/wait", response_model=GoalOut)
async def wait_goal(goal_id: str, payload: WaitGoalIn) -> GoalOut:
    """显式进入等待（G9）：等待不消耗轮预算，屏障满足或超时后唤醒。

    等待必须有真实载体：job/session/delegation 需存在非终态作业，
    pid 需进程存活；seconds 最多 1800 秒。
    """
    service = _get_goal_service()
    wait_on: Dict[str, Any] = {"kind": payload.kind}
    if payload.job_id is not None:
        wait_on["job_id"] = payload.job_id
    if payload.session_id is not None:
        wait_on["session_id"] = payload.session_id
    if payload.pid is not None:
        wait_on["pid"] = payload.pid
    if payload.seconds is not None:
        wait_on["seconds"] = payload.seconds
    try:
        goal = await service.enter_wait(goal_id, wait_on, reason=payload.reason)
        return GoalOut.from_goal(goal)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/{goal_id}/wait", response_model=GoalOut)
async def resolve_goal_wait(goal_id: str) -> GoalOut:
    """提前解除等待：WAITING → PENDING（下一轮驱动继续执行）。"""
    service = _get_goal_service()
    goal = await service.resolve_wait(goal_id)
    if goal is None:
        raise HTTPException(status_code=404, detail="Goal not found")
    return GoalOut.from_goal(goal)


@router.post("/{goal_id}/cancel", response_model=GoalOut)
async def cancel_goal(
    goal_id: str,
    operation_id: Optional[str] = Header(
        default=None, alias="X-Operation-Id", description=_OPERATION_ID_DESCRIPTION
    ),
) -> GoalOut:
    """取消目标执行"""
    service = _get_goal_service()

    async def _cancel() -> Dict[str, Any]:
        goal = await service.cancel_execution(goal_id)
        return GoalOut.from_goal(goal).model_dump()

    try:
        result = await _execute_mutation(
            service, operation_id, goal_id, "cancel_goal", None, _cancel
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return GoalOut(**result)


@router.post("/{goal_id}/block", response_model=GoalOut)
async def block_goal(
    goal_id: str,
    payload: BlockGoalIn,
    operation_id: Optional[str] = Header(
        default=None, alias="X-Operation-Id", description=_OPERATION_ID_DESCRIPTION
    ),
) -> GoalOut:
    """阻塞目标执行（附原因码，不自动续轮）"""
    service = _get_goal_service()

    async def _block() -> Dict[str, Any]:
        reason = BlockReason(code=payload.code, detail=payload.detail)
        goal = await service.block_execution(goal_id, reason)
        return GoalOut.from_goal(goal).model_dump()

    try:
        result = await _execute_mutation(
            service, operation_id, goal_id, "block_goal", payload.model_dump(), _block
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return GoalOut(**result)


@router.post("/{goal_id}/resume", response_model=GoalOut)
async def resume_goal(
    goal_id: str,
    operation_id: Optional[str] = Header(
        default=None, alias="X-Operation-Id", description=_OPERATION_ID_DESCRIPTION
    ),
) -> GoalOut:
    """恢复被阻塞/解除/暂停的目标到 PENDING"""
    service = _get_goal_service()

    async def _resume() -> Dict[str, Any]:
        goal = await service.resume_execution(goal_id)
        return GoalOut.from_goal(goal).model_dump()

    try:
        result = await _execute_mutation(
            service, operation_id, goal_id, "resume_goal", None, _resume
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return GoalOut(**result)


# ─── 续跑控制端点（TEC M1）────────────────────────────────────────────


async def _resolve_continuation_goal(goal_id: str):
    """取目标并校验其已绑定会话（续跑以会话为单位）。"""
    service = _get_goal_service()
    goal = await service.get_goal(goal_id)
    if not goal:
        raise HTTPException(status_code=404, detail="Goal not found")
    if not goal.session_id:
        raise HTTPException(
            status_code=400,
            detail="Goal is not bound to a session; continuation requires a session",
        )
    return goal


def _continuation_status_out(
    goal_id: str, session_id: str
) -> ContinuationStatusOut:
    from backend.services.goal_continuation_driver import get_continuation_driver

    status = get_continuation_driver().continuation_status(session_id)
    target = status.get("target") or {}
    return ContinuationStatusOut(
        goal_id=goal_id,
        session_id=session_id,
        phase=target.get("phase"),
        armed=status["armed"],
        halted=status["halted"],
        inflight=status["inflight"],
        consecutive_blocked=target.get("consecutive_blocked", 0),
        blocked_threshold=BLOCKED_AFTER_CONSECUTIVE_ROUNDS,
        last_continued_at=target.get("last_continued_at"),
    )


@router.post("/{goal_id}/continue", response_model=ContinuationStatusOut)
async def continue_goal(goal_id: str) -> ContinuationStatusOut:
    """授权会话续跑该目标（用户显式 resume）。

    进程重启/会话分叉不会自动继承续跑权，必须经由本端点再次授权。
    """
    goal = await _resolve_continuation_goal(goal_id)
    from backend.services.goal_continuation_driver import get_continuation_driver

    driver = get_continuation_driver()
    driver.arm(goal.session_id, goal_id)
    # 会话此刻多半空闲——踢一轮；若正在跑用户回合，驱动会自行让路。
    driver.notify_session_settled(goal.session_id)
    return _continuation_status_out(goal_id, goal.session_id)


@router.post("/{goal_id}/disarm", response_model=ContinuationStatusOut)
async def disarm_goal(goal_id: str) -> ContinuationStatusOut:
    """撤销会话续跑授权 + 设置目标状态为 DISARMED（不自动执行）。"""
    goal = await _resolve_continuation_goal(goal_id)
    from backend.services.goal_continuation_driver import get_continuation_driver

    get_continuation_driver().disarm(goal.session_id)
    service = _get_goal_service()
    await service.disarm_execution(goal_id)
    return _continuation_status_out(goal_id, goal.session_id)


@router.get("/{goal_id}/continuation", response_model=ContinuationStatusOut)
async def get_goal_continuation(goal_id: str) -> ContinuationStatusOut:
    """查询目标所在会话的续跑状态。"""
    goal = await _resolve_continuation_goal(goal_id)
    return _continuation_status_out(goal_id, goal.session_id)


# ─── 报告与辅助端点 ────────────────────────────────────────────────────


@router.get("/{goal_id}/report", response_model=ExecutionReportOut)
async def get_execution_report(goal_id: str) -> ExecutionReportOut:
    """获取执行报告"""
    service = _get_goal_service()
    try:
        report = await service.get_execution_report(goal_id)
        return ExecutionReportOut(**report)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/{goal_id}/generate-checkpoints", response_model=GenerateCheckpointsOut)
async def generate_checkpoints(goal_id: str) -> GenerateCheckpointsOut:
    """使用 LLM 生成检查点"""
    service = _get_goal_service()
    checkpoint_mgr = _get_checkpoint_manager()

    goal = await service.get_goal(goal_id)
    if not goal:
        raise HTTPException(status_code=404, detail="Goal not found")

    try:
        from backend.orchestration.llm_factory import load_llm_config_from_settings

        llm_config = load_llm_config_from_settings()
    except Exception as e:
        raise HTTPException(
            status_code=503,
            detail=f"LLM not available: {e}",
        )

    checkpoints = await checkpoint_mgr.generate_checkpoints(goal, llm_config=llm_config)

    if checkpoints:
        goal.checkpoints = checkpoints
        await service.update_goal(goal)

    return GenerateCheckpointsOut(
        goal_id=goal_id,
        generated_count=len(checkpoints),
        checkpoints=[CheckpointOut.from_checkpoint(c) for c in checkpoints],
    )


# ─── Idle 端点 ──────────────────────────────────────────────────────

idle_router = APIRouter(prefix="/idle", tags=["idle"])


class IdleActivityIn(BaseModel):
    """用户活动上报"""

    source: str = Field(default="electron", description="上报来源: electron / web")


class IdleStatusOut(BaseModel):
    """空闲状态输出"""

    idle_level: str
    idle_seconds: float
    idle_minutes: float
    last_activity_epoch: float
    short_idle_threshold: int
    deep_idle_threshold: int


@idle_router.post("/activity", status_code=status.HTTP_204_NO_CONTENT)
async def report_idle_activity(payload: IdleActivityIn) -> Response:
    """上报用户活动（Electron IPC 转发）"""
    from backend.services.idle_detector import get_idle_detector

    detector = get_idle_detector()
    detector.report_activity()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@idle_router.get("/status", response_model=IdleStatusOut)
async def get_idle_status() -> IdleStatusOut:
    """获取当前空闲状态"""
    from backend.services.idle_detector import get_idle_detector

    detector = get_idle_detector()
    return IdleStatusOut(**detector.get_status())
