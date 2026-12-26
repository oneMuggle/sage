# ruff: noqa: UP006, UP007, UP035, UP045 — Python 3.8 兼容（win7 LTS）
"""群任务板派活规则（Agent Hive P1，2026-12-26）：确定性纯函数，不落状态。

对标 dsh-Go ``rooms.js`` 的群派发规则（主机只做不花模型额度的事）：

- **就绪**：``state=open`` 且 ``needs`` 全部 done（悬空依赖永不就绪）；
- **空闲座位**：手里没有 doing 任务的座位（按 ``seat_order``）；
- **offer**：按 ``task_order`` 找第一个就绪任务，候选 = 空闲座位中未被
  ``tried``（trouble 记录）且尚未看过（``offered``）者；``for_seat`` 任务
  只给指定座位；取 ``seat_order`` 首位 → ``{"why": "offer"}``；
- **named**：全部候选都已看过一遍仍没人接 → 对第一个未点名的就绪任务点名
  第一候选一次 → ``{"why": "named"}``；
- ``paused`` / ``finished`` / ``round_budget_exhausted``（人说话前 60 轮已满）/
  无就绪 / 无空闲 → ``None``（原因见 :func:`no_offer_reason`）。

``offered``（已看过集合 ``{(task_id, seat_id)}``）与 ``named``（已点名任务
集合）由调用方持有（宿主记忆）；缺省为空集即"首次派活"。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set, Tuple


def ready_task_ids(view: Dict[str, Any]) -> List[str]:
    """就绪任务：open 且 needs 全部 done（悬空依赖视为未满足）。"""
    tasks = view.get("tasks") or {}
    done = {tid for tid, t in tasks.items() if t.get("state") == "done"}
    ready: List[str] = []
    for tid in view.get("task_order") or []:
        task = tasks.get(tid)
        if task is None or task.get("state") != "open":
            continue
        needs = [str(n) for n in (task.get("needs") or [])]
        if any(n not in tasks for n in needs):
            continue
        if all(n in done for n in needs):
            ready.append(tid)
    return ready


def idle_seat_ids(view: Dict[str, Any]) -> List[str]:
    """空闲座位：手里没有 doing 任务的座位（按 seat_order）。"""
    busy: Set[str] = {
        str(t.get("assignee"))
        for t in (view.get("tasks") or {}).values()
        if t.get("state") == "doing" and t.get("assignee")
    }
    return [
        sid
        for sid in (view.get("seat_order") or [])
        if sid in (view.get("seats") or {}) and str(sid) not in busy
    ]


def _as_offered(offered: Optional[Iterable[Any]]) -> Set[Tuple[str, str]]:
    out: Set[Tuple[str, str]] = set()
    for item in offered or ():
        try:
            tid, sid = item
        except (TypeError, ValueError):
            continue
        out.add((str(tid), str(sid)))
    return out


def suggest_next(
    view: Dict[str, Any],
    offered: Optional[Iterable[Any]] = None,
    named: Optional[Iterable[str]] = None,
) -> Optional[Dict[str, str]]:
    """确定性派活建议；无可派返回 ``None``。"""
    if (
        view.get("paused")
        or view.get("finished")
        or view.get("round_budget_exhausted")
    ):
        return None
    ready = ready_task_ids(view)
    if not ready:
        return None
    idle = idle_seat_ids(view)
    if not idle:
        return None
    seen = _as_offered(offered)
    named_set = {str(t) for t in (named or ())}

    for tid in ready:
        task = view["tasks"][tid]
        tried = {str(s) for s in (task.get("tried") or [])}
        for_seat = task.get("for_seat")
        candidates = [
            sid
            for sid in idle
            if sid not in tried
            and (for_seat is None or sid == str(for_seat))
            and (tid, sid) not in seen
        ]
        if candidates:
            return {"task_id": tid, "seat_id": candidates[0], "why": "offer"}

    for tid in ready:
        if tid in named_set:
            continue
        task = view["tasks"][tid]
        tried = {str(s) for s in (task.get("tried") or [])}
        for_seat = task.get("for_seat")
        candidates = [
            sid
            for sid in idle
            if sid not in tried and (for_seat is None or sid == str(for_seat))
        ]
        if candidates:
            return {"task_id": tid, "seat_id": candidates[0], "why": "named"}
    return None


def no_offer_reason(
    view: Dict[str, Any],
    offered: Optional[Iterable[Any]] = None,
    named: Optional[Iterable[str]] = None,
) -> str:
    """``suggest_next`` 返回 None 时的确定性原因（供工具/摘要解释）。

    取值：finished / paused / round_budget_exhausted / no_ready_task /
    no_idle_seat / exhausted（候选被 tried/offered/named 耗尽）。
    """
    _ = (offered, named)  # 仅当候选耗尽时区分 exhausted；语义保留参数
    if view.get("finished"):
        return "finished"
    if view.get("paused"):
        return "paused"
    if view.get("round_budget_exhausted"):
        return "round_budget_exhausted"
    if not ready_task_ids(view):
        return "no_ready_task"
    if not idle_seat_ids(view):
        return "no_idle_seat"
    return "exhausted"


__all__ = ["idle_seat_ids", "no_offer_reason", "ready_task_ids", "suggest_next"]
