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

#: 未读超过此行数时唤醒正文标「…省略 N 条」（dsh-Go 未读 12 条阈值）。
UNREAD_OMIT_THRESHOLD = 12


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




# ---------------------------------------------------------------------------
# 唤醒与未读（Agent Hive P1-8）
# ---------------------------------------------------------------------------


def _seq(event_id: Any) -> int:
    """``e<N>`` → N（非法/缺失 0）；与投影的折叠序一致。"""
    text = str(event_id or "")
    if text.startswith("e") and text[1:].isdigit():
        return int(text[1:])
    return 0


def _visible_unread_messages(
    view: Dict[str, Any], seat_id: str, told_seq: int
) -> List[Dict[str, Any]]:
    """told 游标之后对该座位可见的未读消息（定向仅本人；自己发的不计）。"""
    own = {seat_id, f"seat:{seat_id}"}
    out: List[Dict[str, Any]] = []
    for msg in view.get("messages") or []:
        if _seq(msg.get("event_id")) <= told_seq:
            continue
        if str(msg.get("by") or "") in own:
            continue
        to = [str(t) for t in (msg.get("to") or [])]
        if to and seat_id not in to:
            continue
        out.append(msg)
    return out


def pending_wakes(
    view: Dict[str, Any], told: Optional[Dict[str, str]] = None
) -> List[Dict[str, Any]]:
    """按 dsh-Go 唤醒语义计算待唤醒座位（纯函数）。

    - ``by="user"`` 的发言：to 非空仅唤醒 to 中座位；to 空唤醒全体座位
      （cause=``user_say``）；
    - 任何人的定向发言（to 含该座位且发言人≠本人）→ cause=``mention``；
    - Agent 对全员发言（to 空、by≠user）**不叫醒**（并入下次唤醒正文）；
    - 未读 = told 游标后对该座位可见的消息数（>UNREAD_OMIT_THRESHOLD 时
      ``omitted`` 记超出数）。
    """
    cursor = dict(told or {})
    wakes: List[Dict[str, Any]] = []
    seats = view.get("seats") or {}
    for sid in view.get("seat_order") or []:
        if sid not in seats:
            continue
        unread = _visible_unread_messages(view, sid, _seq(cursor.get(sid)))
        if not unread:
            continue
        own = {sid, f"seat:{sid}"}
        cause: Optional[str] = None
        for msg in unread:
            by = str(msg.get("by") or "")
            to = [str(t) for t in (msg.get("to") or [])]
            if by == "user":
                cause = "user_say"
                break
            if sid in to and by not in own:
                cause = "mention"
        if cause is None:
            continue
        wakes.append(
            {
                "seat_id": sid,
                "cause": cause,
                "unread": len(unread),
                "omitted": max(0, len(unread) - UNREAD_OMIT_THRESHOLD),
                "last_event_id": unread[-1].get("event_id"),
            }
        )
    return wakes


def build_wake_text(
    view: Dict[str, Any], seat_id: str, told_event_id: Optional[str] = None
) -> str:
    """按当前最新群状态生成唤醒正文（送达时调用）：未读 + 可认领任务。"""
    seat = (view.get("seats") or {}).get(seat_id) or {}
    title = str(view.get("title") or "未命名群")
    unread = _visible_unread_messages(view, seat_id, _seq(told_event_id))
    omitted = max(0, len(unread) - UNREAD_OMIT_THRESHOLD)
    shown = unread[-UNREAD_OMIT_THRESHOLD:] if omitted else unread
    lines = [f"【群「{title}」唤醒 · 座位 {seat_id} {seat.get('name', seat_id)}】"]
    note = f"（…省略 {omitted} 条）" if omitted else ""
    lines.append(f"未读 {len(unread)} 条{note}：")
    for msg in shown:
        to = [str(t) for t in (msg.get("to") or [])]
        to_part = f"（to {','.join(to)}）" if to else ""
        text = " ".join(str(msg.get("text") or "").split())[:120]
        lines.append(f"- {msg.get('by')}{to_part}：{text}")
    mine: List[str] = []
    tasks = view.get("tasks") or {}
    for tid in ready_task_ids(view):
        task = tasks.get(tid) or {}
        fseat = task.get("for_seat")
        if fseat and str(fseat) != seat_id:
            continue
        suffix = f"（for {fseat}）" if fseat else ""
        mine.append(f"- {tid} {task.get('title')}{suffix}")
    if mine:
        lines.append("当前可认领/指派的任务：")
        lines.extend(mine)
    return "\n".join(lines)


__all__ = [
    "UNREAD_OMIT_THRESHOLD",
    "build_wake_text",
    "idle_seat_ids",
    "no_offer_reason",
    "pending_wakes",
    "ready_task_ids",
    "suggest_next",
]
