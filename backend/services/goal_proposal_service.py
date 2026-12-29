# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""目标立项提案服务（v56）。

流程：对话侧 ``goal_draft`` 工具或 UI 预览产出「提案 payload」（契约 /
检查点 / 门禁 / 预算 / 时窗 / 触发条件 / 验收模式 + 实施计划），落
``goal_proposals`` 表；用户确认后由 :func:`confirm_proposal` 创建 Goal
并把计划落成 ``goal_plan_revisions`` 的已批准基线。

设计约束：
- **草稿不落目标**：提案只是 JSON，确认那一刻才创建 Goal（KISS，不引入
  DRAFT 持久化状态）。
- **幂等确认**：同一提案重复确认直接返回首次创建的目标。
- **计划预览只读**：:func:`preview_plan_steps` 用 Planner 分解请求但不执行
  任何任务，失败返回空列表（不阻断立项）。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Optional

from backend.data.goal_proposal_repository import (
    PROPOSAL_STATUS_CONFIRMED,
    PROPOSAL_STATUS_PENDING,
    GoalProposalRepository,
)
from backend.domain.autonomous_goals import (
    Checkpoint,
    CheckpointType,
    ExecutionBudget,
    Goal,
    GoalContract,
    TimeWindow,
)
from backend.domain.execution_conditions import (
    ConditionType,
    ExecutionCondition,
    TriggerMode,
)
from backend.services.goal_gates import normalize_quality_gates
from backend.services.goal_service import GoalService

logger = logging.getLogger(__name__)

#: 提案最多携带的检查点 / 计划步骤条数（防 payload 膨胀）。
MAX_PROPOSAL_CHECKPOINTS = 30
MAX_PROPOSAL_PLAN_STEPS = 30


class GoalProposalError(Exception):
    """提案操作错误（路由层按 ``status_code`` 映射 HTTP 状态）。"""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(f"{code}: {message}")


def new_proposal_id() -> str:
    return f"goalprop_{uuid.uuid4().hex[:12]}"


def normalize_checkpoint_dict(raw: Dict[str, Any]) -> Dict[str, Any]:
    """把检查点 dict 归一为存储形态（缺 id 自动生成，weight 默认 1.0）。"""
    if not isinstance(raw, dict):
        raise ValueError("检查点必须是对象")
    cp_type = str(raw.get("type") or "file").strip().lower()
    if cp_type not in {t.value for t in CheckpointType}:
        raise ValueError(f"未知检查点类型: {cp_type}")
    description = str(raw.get("description") or "").strip()
    if not description:
        raise ValueError("检查点必须以非空 description 说明验收要求")
    cp_id = str(raw.get("id") or "").strip() or f"cp_{uuid.uuid4().hex[:8]}"
    try:
        weight = float(raw.get("weight", 1.0))
    except (TypeError, ValueError):
        weight = 1.0
    if not (0 < weight <= 100):
        weight = 1.0
    return {
        "id": cp_id,
        "type": cp_type,
        "description": description[:500],
        "verification_command": (
            str(raw.get("verification_command") or "").strip() or None
        ),
        "file_path": str(raw.get("file_path") or "").strip() or None,
        "expected_pattern": (
            str(raw.get("expected_pattern") or "").strip() or None
        ),
        "verified": False,
        "verified_at": None,
        "weight": weight,
    }


def _time_window_from_dict(data: Optional[Dict[str, Any]]) -> TimeWindow:
    if not data:
        return TimeWindow()
    return TimeWindow.from_dict(data)


def _budget_from_dict(data: Optional[Dict[str, Any]]) -> ExecutionBudget:
    if not data:
        return ExecutionBudget()
    return ExecutionBudget.from_dict(data)


def _conditions_from_list(items: Any) -> List[ExecutionCondition]:
    conditions: List[ExecutionCondition] = []
    for item in items or []:
        if not isinstance(item, dict):
            raise ValueError("execution_conditions 条目必须是对象")
        conditions.append(
            ExecutionCondition(
                type=ConditionType(str(item.get("type") or "")),
                params=dict(item.get("params") or {}),
            )
        )
    return conditions


def build_proposal_payload(raw: Dict[str, Any]) -> Dict[str, Any]:
    """把字段拼成规范化提案 payload；字段非法抛 ``ValueError``。"""
    name = str(raw.get("name") or "").strip()
    description = str(raw.get("description") or "").strip()
    if not name:
        raise ValueError("提案缺少目标名称")
    if not description:
        raise ValueError("提案缺少目标描述")
    contract_raw = raw.get("contract")
    contract = (
        GoalContract.from_dict(contract_raw)
        if isinstance(contract_raw, dict)
        else None
    )
    checkpoints = [
        normalize_checkpoint_dict(c)
        for c in (raw.get("checkpoints") or [])
    ][:MAX_PROPOSAL_CHECKPOINTS]
    quality_gates = normalize_quality_gates(raw.get("quality_gates") or [])
    budget = _budget_from_dict(dict(raw.get("budget") or {})).to_dict()
    time_window = _time_window_from_dict(
        dict(raw.get("time_window") or {})
    ).to_dict()
    trigger_mode = str(raw.get("trigger_mode") or "immediate").strip()
    if trigger_mode not in ("immediate", "conditional"):
        raise ValueError("trigger_mode 必须是 immediate 或 conditional")
    conditions = [
        {
            "type": str(c.get("type") or ""),
            "params": dict(c.get("params") or {}),
        }
        for c in (raw.get("execution_conditions") or [])
        if isinstance(c, dict)
    ]
    if trigger_mode == "conditional" and not conditions:
        raise ValueError("conditional 目标至少需要一个执行条件")
    session_id = raw.get("session_id")
    session_id = str(session_id).strip() if session_id else None
    plan = [
        {
            "task_id": str(p.get("task_id") or ""),
            "description": str(p.get("description") or ""),
        }
        for p in (raw.get("plan") or [])
        if isinstance(p, dict)
    ][:MAX_PROPOSAL_PLAN_STEPS]
    return {
        "name": name[:200],
        "description": description[:5000],
        "contract": contract.to_dict() if contract else None,
        "checkpoints": checkpoints,
        "quality_gates": quality_gates,
        "budget": budget,
        "time_window": time_window,
        "trigger_mode": trigger_mode,
        "execution_conditions": conditions,
        "fresh_context": bool(raw.get("fresh_context", False)),
        "require_acceptance": bool(raw.get("require_acceptance", False)),
        "session_id": session_id,
        "plan": plan,
    }


def store_proposal(
    session_id: Optional[str],
    payload: Dict[str, Any],
    proposal_repo: Optional[GoalProposalRepository] = None,
) -> Dict[str, Any]:
    """落库一条 pending 提案，返回仓储行 dict。"""
    repo = proposal_repo or GoalProposalRepository()
    return repo.create(new_proposal_id(), session_id, payload)


async def create_goal_from_proposal_payload(
    payload: Dict[str, Any],
    service: GoalService,
    session_id: Optional[str] = None,
) -> Goal:
    """按提案 payload 创建 Goal（并把已批准计划落成基线）。

    ``session_id`` 为提案行的会话绑定（payload 未内联时回退用它）。
    """
    contract = GoalContract.from_dict(payload.get("contract"))
    checkpoints = [
        Checkpoint.from_dict(normalize_checkpoint_dict(c))
        for c in (payload.get("checkpoints") or [])
    ]
    goal = await service.create_goal(
        name=str(payload.get("name") or ""),
        description=str(payload.get("description") or ""),
        time_window=_time_window_from_dict(payload.get("time_window")),
        budget=_budget_from_dict(payload.get("budget")),
        session_id=payload.get("session_id") or session_id,
        trigger_mode=TriggerMode(payload.get("trigger_mode") or "immediate"),
        execution_conditions=_conditions_from_list(
            payload.get("execution_conditions")
        ),
        quality_gates=payload.get("quality_gates") or [],
        fresh_context=bool(payload.get("fresh_context", False)),
        checkpoints=checkpoints,
        contract=contract,
        require_acceptance=bool(payload.get("require_acceptance", False)),
    )
    plan = payload.get("plan") or []
    if plan:
        try:
            service.goal_repo.record_plan_revision(
                goal.id, plan, reason="proposal approved"
            )
        except Exception:  # noqa: BLE001 — 计划基线失败不阻断立项
            logger.debug(
                "record proposal plan revision failed", exc_info=True
            )
    return goal


async def confirm_proposal(
    proposal_id: str,
    service: GoalService,
    proposal_repo: Optional[GoalProposalRepository] = None,
) -> tuple:
    """确认提案 → 创建 Goal（幂等）。返回 ``(goal, proposal)``。"""
    repo = proposal_repo or GoalProposalRepository()
    proposal = repo.get(proposal_id)
    if proposal is None:
        raise GoalProposalError("proposal-not-found", "提案不存在", 404)
    if proposal["status"] == PROPOSAL_STATUS_CONFIRMED:
        existing = service.goal_repo.get(
            proposal.get("created_goal_id") or ""
        )
        if existing is None:
            raise GoalProposalError(
                "proposal-goal-missing",
                "提案已确认但目标不存在",
                409,
            )
        return existing, proposal
    if proposal["status"] != PROPOSAL_STATUS_PENDING:
        raise GoalProposalError(
            "proposal-dismissed", "提案已忽略，无法确认", 409
        )
    payload = proposal.get("payload") or {}
    try:
        goal = await create_goal_from_proposal_payload(
            payload, service, session_id=proposal.get("session_id")
        )
    except ValueError as exc:
        raise GoalProposalError("proposal-invalid", str(exc), 400) from exc
    repo.mark_confirmed(proposal_id, goal.id)
    refreshed = repo.get(proposal_id) or proposal
    return goal, refreshed


async def preview_plan_steps(request_text: str) -> List[Dict[str, str]]:
    """Planner 只读预分解（不执行）—— 立项前展示的「实施计划」。"""
    try:
        from backend.orchestration.planner import Planner
        from backend.orchestration.task_registry import TaskRegistry
        from backend.orchestration.team_registry import TeamRegistry

        planner = Planner(
            task_registry=TaskRegistry(),
            team_registry=TeamRegistry(),
            auto_configure=True,
        )
        plan = await planner.decompose_request(
            request_text,
            context={"source": "goal_proposal_preview"},
        )
        steps = [
            {
                "task_id": str(getattr(task, "task_id", "")),
                "description": str(getattr(task, "description", "")),
            }
            for task in (plan.tasks or [])
        ]
        return steps[:MAX_PROPOSAL_PLAN_STEPS]
    except Exception:  # noqa: BLE001 — 计划预览失败不阻断立项
        logger.warning("proposal plan preview failed", exc_info=True)
        return []
