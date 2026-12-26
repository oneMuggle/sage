"""dispatch_subagents 调用参数对计划的覆盖（M3，2026-12-26）。

背景：P2-7 计划权威让 goal/agent 以计划为准，但调用参数与计划冲突时
静默丢弃了 conductor 的修正 —— f62999e2 实测：conductor 在 dispatch 参数里
写了"改用 bash 读取"的修正 goal，被执行层按计划 goal（被 scout 错误
前提污染）覆盖，且没有任何提示。

修复：差异视为**计划修订** —— 写回计划项 + 发布 ``run.plan.updated``
（action=override）+ 修订落库（reason=dispatch_override），并在聚合结果
头部给 conductor 一句显式回执。参考 ZCode ``AmendWorkflow``（停前驱/启后继、
已完成 ask 走缓存）与 deepseek-harness task-board 的 CAS 修订语义。

累积状态挂在 dispatcher 上（``_dispatch_override_pending`` /
``_dispatch_override_notes`` / ``_dispatch_override_notice``），同包协作的
私有约定 —— 让 chat_dispatcher 的改动保持零行增长（架构棘轮）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

__all__ = [
    "apply_dispatch_overrides",
    "publish_plan_overrides",
    "override_notice",
]


def apply_dispatch_overrides(
    plan_item: Dict[str, Any],
    raw: Dict[str, Any],
    dispatcher: Any,
) -> Tuple[str, str]:
    """应用调用参数相对计划的差异；返回 ``(agent_id, goal)``。

    - 调用未提供或与计划相等的字段保持计划值（计划权威不变）；
    - 冲突字段写回 ``plan_item`` 并把字段名记入 dispatcher 的待发布累积。
    """
    task_id = str(plan_item.get("task_id") or raw.get("task_id") or "")
    agent_id = str(plan_item.get("agent_id", raw.get("agent_id", "primary")))
    goal = str(plan_item.get("goal", raw.get("goal", "")))
    # 显式编辑过（update_pending_task / add_task_to_plan 等，人工或 LLM 修订）
    # 的计划项保持计划权威 —— 调用参数不得回滚最新编辑。
    if task_id in getattr(dispatcher, "_adjusted_plan_ids", set()):
        return agent_id, goal
    changed: List[str] = []
    raw_goal = raw.get("goal")
    if isinstance(raw_goal, str) and raw_goal.strip() and raw_goal != goal:
        plan_item["goal"] = goal = raw_goal
        changed.append("goal")
    raw_agent = raw.get("agent_id")
    if isinstance(raw_agent, str) and raw_agent and raw_agent != agent_id:
        plan_item["agent_id"] = agent_id = raw_agent
        changed.append("agent_id")
    if changed and task_id:
        pending = getattr(dispatcher, "_dispatch_override_pending", None)
        if pending is None:
            pending = {}
            dispatcher._dispatch_override_pending = pending  # noqa: SLF001
        pending.setdefault(task_id, []).extend(changed)
    return agent_id, goal


def publish_plan_overrides(dispatcher: Any) -> None:
    """待发布覆盖 → plan_updated 事件 + 修订落库 + 聚合回执留痕（best-effort）。"""
    overrides: Dict[str, List[str]] = getattr(
        dispatcher, "_dispatch_override_pending", {}
    )
    dispatcher._dispatch_override_pending = {}  # noqa: SLF001 — 同包协作
    if not overrides:
        return
    merged: Dict[str, List[str]] = {
        **getattr(dispatcher, "_dispatch_override_notes", {}),
        **overrides,
    }
    dispatcher._dispatch_override_notes = merged  # noqa: SLF001 — 同包协作
    dispatcher._dispatch_override_notice = override_notice(merged)  # noqa: SLF001
    dispatcher._publish_plan_updated({"action": "override", "overrides": overrides})
    dispatcher._persist_plan("dispatch_override")


def override_notice(overrides: Dict[str, List[str]]) -> str:
    """聚合头部给 conductor 的显式回执（无覆盖返回空串）。"""
    if not overrides:
        return ""
    parts = [
        f"{task_id}（{'/'.join(fields)}）"
        for task_id, fields in overrides.items()
    ]
    return (
        f"- 计划已按 dispatch 调用参数修订：{', '.join(parts)}"
        "（reason=dispatch_override，已写入修订历史）。\n"
    )
