# ruff: noqa: UP006, UP007, UP035, UP045 — Python 3.8 兼容（win7 LTS）
"""群（room）事件记录的确定性投影（Agent Hive P1，2026-12-26）。

对标 dsh-Go ``room.js``：群就是成员写下的事件记录，样子由记录按固定规则
算出 —— 同一批记录在任何时候折叠出同一个视图，**与到达顺序无关**。

折叠规则（文档化契约）：

1. 事件按 ``event_id`` 数值后缀（``e1, e2, ...``）升序折叠；输入顺序不影响结果。
2. ``open`` 记录标题/工作目录/each；``seat`` 增座位（座位是"会话"不是 Agent）。
3. ``add`` 建任务（``state=open``、``rev=event_id``）；重复 task_id 忽略。
4. ``task`` 变更 CAS：``on_rev`` 为空或等于任务当前 ``rev`` → 接受；否则按
   确定性裁决 :func:`_change_wins`：
   - 新 change=``done`` 胜（先看做没做完）；
   - 当前 ``done`` 不接受回退；
   - 其余按进度序 ``open(0) < doing(1) = need(1)``，进度更远者胜，同态后到者胜。
   落选不丢：记入 ``task["others"]``。
5. 任何被接受的 ``add``/``task`` 变更使 ``finished`` 复位（旧复核作废）。
6. ``trouble``（seat_id+task_id）把 seat 记入 ``task["tried"]``；若该 seat 正
   doing 此任务 → 任务放回 ``open`` 并清 assignee。
7. ``finished`` 仅当已有任务且全部 ``done`` **且** 最近一次任务改动之后存在
   整体复核（``review`` 事件）时生效；否则忽略。新 ``add``/``task`` 变更同时
   作废 ``finished`` 与复核。
8. **轮次预算**：每接受一次 ``doing`` 变更计一轮（``rounds``）；达到
   ``MAX_ROOM_ROUNDS``（60，对齐 dsh-Go BUDGET=60）即 ``round_budget_exhausted``；
   ``say``（``by="user"``）清零。
9. ``review`` 事件（payload {seat_id, summary}）记入 ``reviews`` 并置
   ``review_complete``；座位无效/摘要为空则忽略。``doing`` 变更可带
   ``dispatch_id`` → 记入该座位 ``last_dispatch_id``（座位会话延续用）。
10. ``afresh`` 事件（payload {seat_id, reason?}）重置该座位：清
   ``last_dispatch_id`` 并记 ``afresh_event``（会话丢失换新，下次派发重建上下文）。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Optional

#: 事件类型全集（本模块只认这些；其它 kind 忽略）。
EVENT_KINDS = (
    "open",
    "seat",
    "say",
    "add",
    "task",
    "paused",
    "trouble",
    "review",
    "afresh",
    "finished",
)

#: 任务状态机取值。
TASK_STATES = ("open", "doing", "need", "done")

#: 每房间轮次预算（人说话前最多接受的 doing 变更数；dsh-Go BUDGET=60）。
MAX_ROOM_ROUNDS = 60

#: 进度序（CAS 冲突裁决用）：done 单独优先，其余按此序。
_STATE_PROGRESS = {"open": 0, "doing": 1, "need": 1, "done": 2}


def _event_seq(event_id: Any) -> int:
    """解析 ``e<N>`` 逻辑时钟序号；非法/缺失回退 0（稳定排序兜底）。"""
    text = str(event_id or "")
    if text.startswith("e") and text[1:].isdigit():
        return int(text[1:])
    return 0


def _event_sort_key(event: Dict[str, Any]) -> Any:
    return (_event_seq(event.get("event_id")), str(event.get("event_id") or ""))


def _empty_view() -> Dict[str, Any]:
    return {
        "room_id": None,
        "title": "",
        "cwd": None,
        "each": False,
        "seats": {},
        "seat_order": [],
        "tasks": {},
        "task_order": [],
        "messages": [],
        "paused": False,
        "troubles": [],
        "reviews": [],
        "review_complete": False,
        "review_event": None,
        "rounds": 0,
        "round_budget": MAX_ROOM_ROUNDS,
        "round_budget_exhausted": False,
        "finished": False,
        "finished_event": None,
        "rev": None,
    }


def _seat_from_by(by: Any) -> Optional[str]:
    """从 ``by``（``seat:<sid>``）解析执行座位。"""
    text = str(by or "")
    if text.startswith("seat:"):
        return text[len("seat:"):] or None
    return None


def _new_task(event: Dict[str, Any], payload: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "task_id": str(payload.get("task_id") or event.get("event_id") or ""),
        "title": str(payload.get("title") or ""),
        "details": str(payload.get("details") or ""),
        "needs": [str(n) for n in (payload.get("needs") or [])],
        "for_seat": payload.get("for_seat"),
        "state": "open",
        "rev": event.get("event_id"),
        "assignee": None,
        "tried": [],
        "others": [],
        "history": [],
    }


def _change_wins(change: str, event_id: Any, task: Dict[str, Any]) -> bool:
    """CAS 冲突裁决：新变更是否胜过当前状态（规则见模块 docstring 第 4 条）。"""
    current = task["state"]
    if change == "done":
        return True
    if current == "done":
        return False
    new_rank = _STATE_PROGRESS.get(change, 0)
    cur_rank = _STATE_PROGRESS.get(current, 0)
    if new_rank != cur_rank:
        return new_rank > cur_rank
    # 数值序号比较（字符串比较在 e9→e10 跨位数时会颠倒顺序）。
    return _event_seq(event_id) > _event_seq(task.get("rev"))


def _apply_task_change(
    view: Dict[str, Any], event: Dict[str, Any], payload: Dict[str, Any]
) -> None:
    tid = str(payload.get("task_id") or "")
    task = view["tasks"].get(tid)
    if task is None:
        return
    change = payload.get("change")
    if change not in TASK_STATES:
        return
    on_rev = event.get("on_rev")
    accept = (
        on_rev is None
        or on_rev == task["rev"]
        or _change_wins(change, event.get("event_id"), task)
    )
    if not accept:
        task["others"].append(
            {
                "event_id": event.get("event_id"),
                "change": change,
                "by": event.get("by"),
                "on_rev": on_rev,
            }
        )
        return
    task["state"] = change
    task["rev"] = event.get("event_id")
    seat = str(payload.get("seat_id") or "") or _seat_from_by(event.get("by"))
    if change == "doing":
        task["assignee"] = seat or None
        view["rounds"] = int(view.get("rounds") or 0) + 1
        if view["rounds"] >= MAX_ROOM_ROUNDS:
            view["round_budget_exhausted"] = True
        if seat and payload.get("dispatch_id"):
            seat_state = view["seats"].get(seat)
            if seat_state is not None:
                seat_state["last_dispatch_id"] = str(payload.get("dispatch_id"))
    elif change == "open":
        task["assignee"] = None
    elif change == "done":
        if seat and not task.get("assignee"):
            task["assignee"] = seat
        report = payload.get("report")
        if isinstance(report, dict):
            task["report"] = report
        made = payload.get("made")
        task["made"] = [str(m) for m in made] if isinstance(made, list) else []
    task["history"].append(
        {"event_id": event.get("event_id"), "change": change, "by": event.get("by")}
    )
    view["finished"] = False
    view["finished_event"] = None
    view["review_complete"] = False
    view["review_event"] = None


def _all_tasks_done(view: Dict[str, Any]) -> bool:
    tasks = view["tasks"]
    return bool(tasks) and all(t["state"] == "done" for t in tasks.values())


def project_room(events: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """把一组房间事件折叠成确定性视图（与输入顺序无关）。"""
    ordered = sorted(
        (e for e in (events or []) if isinstance(e, dict)),
        key=_event_sort_key,
    )
    view = _empty_view()
    if ordered:
        view["room_id"] = ordered[0].get("room_id")
    for event in ordered:
        kind = event.get("kind")
        payload = event.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        if kind == "open":
            view["title"] = str(payload.get("title") or view["title"])
            if "cwd" in payload:
                view["cwd"] = payload.get("cwd")
            view["each"] = bool(payload.get("each"))
        elif kind == "seat":
            seat_id = str(payload.get("seat_id") or "")
            if not seat_id or seat_id in view["seats"]:
                continue
            view["seats"][seat_id] = {
                "seat_id": seat_id,
                "name": str(payload.get("name") or seat_id),
                "agent_id": str(payload.get("agent_id") or ""),
                "last_dispatch_id": None,
                "afresh_event": None,
            }
            view["seat_order"].append(seat_id)
        elif kind == "say":
            view["messages"].append(
                {
                    "event_id": event.get("event_id"),
                    "time": event.get("time"),
                    "by": event.get("by"),
                    "text": str(payload.get("text") or ""),
                    "to": [str(t) for t in (payload.get("to") or [])],
                }
            )
            if str(event.get("by") or "") == "user":
                view["rounds"] = 0
                view["round_budget_exhausted"] = False
        elif kind == "add":
            tid = str(payload.get("task_id") or "")
            if tid and tid not in view["tasks"]:
                view["tasks"][tid] = _new_task(event, payload)
                view["task_order"].append(tid)
                view["finished"] = False
                view["finished_event"] = None
                view["review_complete"] = False
                view["review_event"] = None
        elif kind == "task":
            _apply_task_change(view, event, payload)
        elif kind == "paused":
            view["paused"] = bool(payload.get("paused"))
        elif kind == "trouble":
            view["troubles"].append(
                {
                    "event_id": event.get("event_id"),
                    "time": event.get("time"),
                    "seat_id": payload.get("seat_id"),
                    "task_id": payload.get("task_id"),
                    "reason": str(payload.get("reason") or ""),
                }
            )
            task = view["tasks"].get(str(payload.get("task_id") or ""))
            seat_id = payload.get("seat_id")
            if task is not None and seat_id:
                seat_text = str(seat_id)
                if seat_text not in task["tried"]:
                    task["tried"].append(seat_text)
                if task["state"] == "doing" and task.get("assignee") == seat_text:
                    task["state"] = "open"
                    task["assignee"] = None
                    task["rev"] = event.get("event_id") or task["rev"]
                    view["finished"] = False
                    view["finished_event"] = None
                    view["review_complete"] = False
                    view["review_event"] = None
        elif kind == "review":
            seat_id = str(payload.get("seat_id") or "")
            summary = str(payload.get("summary") or "")[:500]
            if seat_id and seat_id in view["seats"] and summary.strip():
                view["reviews"].append(
                    {
                        "event_id": event.get("event_id"),
                        "time": event.get("time"),
                        "seat_id": seat_id,
                        "summary": summary,
                    }
                )
                view["review_complete"] = True
                view["review_event"] = event.get("event_id")
        elif kind == "afresh":
            sid = str(payload.get("seat_id") or "")
            seat_state = view["seats"].get(sid)
            if seat_state is not None:
                seat_state["last_dispatch_id"] = None
                seat_state["afresh_event"] = event.get("event_id")
        elif kind == "finished":
            if _all_tasks_done(view) and view.get("review_complete"):
                view["finished"] = True
                view["finished_event"] = event.get("event_id")
    view["rev"] = ordered[-1].get("event_id") if ordered else None
    return view


__all__ = ["EVENT_KINDS", "TASK_STATES", "project_room"]
