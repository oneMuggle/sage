# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""G21：目标结果收件箱 —— 跨状态聚合「需要用户处理什么」。

四桶确定性视图（无 LLM）：

- ``awaiting_acceptance``：AWAITING_ACCEPTANCE（等用户验收）；
- ``needs_attention``：BLOCKED / FAILED / USAGE_LIMITED（需人工介入）；
- ``recovered``：PAUSED 且 ``status_reason.code == "restart"``（崩溃恢复
  后回退暂停，需用户显式 resume）；
- ``recent_completed``：最近 ``recent_days`` 天内 COMPLETED（按完成时间倒序）。

另带 ``recovery``：最近一次启动期恢复报告（task_recovery 记录），让用户
看到"上次崩溃后系统替我做了什么"。

G23：每条目带 ``actions``（确定性推导的可用动作 id 列表，与既有端点
一一对应：``accept`` / ``reject`` / ``resume`` / ``cancel``），前端收件箱
视图据此渲染「一键处理」按钮，动作本身仍走既有端点。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from backend.data.goal_repository import GoalRepository
from backend.domain.autonomous_goals import Goal, GoalStatus
from backend.utils.timezones import utc_now

#: 收件箱条目 summary / reason_detail 字段限长。
INBOX_SUMMARY_LIMIT = 300
#: PAUSED / COMPLETED 需要二次过滤（restart 恢复 / 时间窗），先多取再筛。
_SCAN_LIMIT = 200

_NEEDS_ATTENTION_STATUSES = (
    GoalStatus.BLOCKED,
    GoalStatus.FAILED,
    GoalStatus.USAGE_LIMITED,
)


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def _reason(goal: Goal) -> Tuple[Optional[str], Optional[str]]:
    """(reason_code, reason_detail)：优先 status_reason，再 block_reason、last_error。"""
    reason_code: Optional[str] = None
    reason_detail: Optional[str] = None
    if isinstance(goal.status_reason, dict):
        reason_code = goal.status_reason.get("code") or None
        reason_detail = goal.status_reason.get("detail") or None
    if reason_code is None and isinstance(goal.block_reason, dict):
        reason_code = goal.block_reason.get("code") or None
        reason_detail = reason_detail or goal.block_reason.get("detail") or None
    if reason_detail is None:
        reason_detail = goal.last_error
    return reason_code, reason_detail


def _actions_for(goal: Goal) -> List[str]:
    """G23：按状态确定性推导收件箱可用动作（与既有端点一一对应）。

    - AWAITING_ACCEPTANCE → ``["accept", "reject"]``
    - BLOCKED / USAGE_LIMITED / PAUSED（recovered）→ ``["resume", "cancel"]``
    - FAILED / COMPLETED 等 → ``[]``（终态不可逆，无可执行动作）
    """
    status = goal.status
    if status == GoalStatus.AWAITING_ACCEPTANCE:
        return ["accept", "reject"]
    if status in (
        GoalStatus.BLOCKED,
        GoalStatus.USAGE_LIMITED,
        GoalStatus.PAUSED,
    ):
        return ["resume", "cancel"]
    return []


def _inbox_item(goal: Goal, needs_action: bool) -> Dict[str, Any]:
    reason_code, reason_detail = _reason(goal)
    summary = (
        (goal.delivery_summary or "").strip()
        or (goal.last_error or "").strip()
        or (reason_detail or "").strip()
    )
    updated = goal.progress_updated_at or goal.completed_at or goal.created_at
    return {
        "goal_id": goal.id,
        "name": goal.name,
        "status": goal.status.value,
        "reason_code": reason_code,
        "reason_detail": (reason_detail or "")[:INBOX_SUMMARY_LIMIT],
        "summary": summary[:INBOX_SUMMARY_LIMIT],
        "updated_at": _iso(updated),
        "completed_at": _iso(goal.completed_at),
        "needs_action": needs_action,
        "actions": _actions_for(goal),
    }


def _updated_key(item: Dict[str, Any]) -> str:
    return str(item.get("updated_at") or "")


def _recovery_report() -> Optional[Dict[str, Any]]:
    try:
        from backend.services.task_recovery import get_last_recovery_report

        return get_last_recovery_report()
    except Exception:  # noqa: BLE001 — 收件箱构建绝不因恢复报告失败
        return None


def build_goal_inbox(
    repo: Optional[GoalRepository] = None,
    now: Optional[datetime] = None,
    recent_days: int = 7,
    limit: int = 20,
) -> Dict[str, Any]:
    """构建收件箱四桶视图。counts 为全量计数，桶内条目按 limit 截断。"""
    repository = repo or GoalRepository()
    current = now or utc_now()
    cutoff = current - timedelta(days=recent_days)
    page = max(int(limit), 1)

    awaiting_items = [
        _inbox_item(goal, needs_action=True)
        for goal in repository.list_all(
            status=GoalStatus.AWAITING_ACCEPTANCE, limit=_SCAN_LIMIT
        )
    ]
    awaiting_items.sort(key=_updated_key, reverse=True)

    attention_items: List[Dict[str, Any]] = []
    for status in _NEEDS_ATTENTION_STATUSES:
        attention_items.extend(
            _inbox_item(goal, needs_action=True)
            for goal in repository.list_all(status=status, limit=_SCAN_LIMIT)
        )
    attention_items.sort(key=_updated_key, reverse=True)

    recovered_items: List[Dict[str, Any]] = []
    for goal in repository.list_all(status=GoalStatus.PAUSED, limit=_SCAN_LIMIT):
        code = (goal.status_reason or {}).get("code")
        if code == "restart":
            recovered_items.append(_inbox_item(goal, needs_action=True))
    recovered_items.sort(key=_updated_key, reverse=True)

    completed_items: List[Dict[str, Any]] = []
    for goal in repository.list_all(
        status=GoalStatus.COMPLETED, limit=_SCAN_LIMIT
    ):
        completed_at = goal.completed_at
        if completed_at is None or completed_at < cutoff:
            continue
        completed_items.append(_inbox_item(goal, needs_action=False))
    completed_items.sort(
        key=lambda item: str(item.get("completed_at") or ""), reverse=True
    )

    counts = {
        "awaiting_acceptance": len(awaiting_items),
        "needs_attention": len(attention_items),
        "recovered": len(recovered_items),
        "recent_completed": len(completed_items),
    }
    counts["total"] = sum(counts.values())
    return {
        "generated_at": current.isoformat(),
        "counts": counts,
        "awaiting_acceptance": awaiting_items[:page],
        "needs_attention": attention_items[:page],
        "recovered": recovered_items[:page],
        "recent_completed": completed_items[:page],
        "recovery": _recovery_report(),
    }
