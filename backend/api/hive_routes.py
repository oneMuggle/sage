# ruff: noqa: UP006, UP007, UP035, UP045 — Python 3.8 兼容（win7 LTS）
"""蜂巢群（Hive room）REST 端点（Agent Hive P1，2026-12-26）。

挂载于 ``/api/v1/hive/rooms``（``backend/main.py`` include_router）。全部
委托 :class:`HiveRoomService`：``ValueError`` 统一映射 400，``room_not_found``
映射 404；命令端点返回最新投影 view。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.orchestration.hive.room_service import HiveRoomService

router = APIRouter(prefix="/hive/rooms", tags=["hive"])


def _service() -> HiveRoomService:
    return HiveRoomService()


def _http_error(exc: ValueError) -> HTTPException:
    text = str(exc)
    if text.startswith("room_not_found"):
        return HTTPException(status_code=404, detail=text)
    return HTTPException(status_code=400, detail=text)


class SeatIn(BaseModel):
    agent_id: str
    name: Optional[str] = None


class RoomOpenIn(BaseModel):
    title: str = "未命名群"
    seats: List[SeatIn] = Field(default_factory=list)
    each: bool = False
    cwd: Optional[str] = None


class SayIn(BaseModel):
    text: str
    to: Optional[List[str]] = None


class TaskAddIn(BaseModel):
    title: str
    details: str = ""
    needs: Optional[List[str]] = None
    task_id: Optional[str] = None
    for_seat: Optional[str] = None


class TaskChangeIn(BaseModel):
    change: str
    on_rev: Optional[str] = None
    report: Optional[Dict[str, Any]] = None
    made: Optional[List[str]] = None
    by: str = "user"


class PausedIn(BaseModel):
    paused: bool


class TroubleIn(BaseModel):
    reason: str
    seat_id: Optional[str] = None
    task_id: Optional[str] = None


class ReviewIn(BaseModel):
    seat_id: str
    summary: str


class AfreshIn(BaseModel):
    seat_id: str
    reason: str = ""


@router.post("")
def open_room(payload: RoomOpenIn) -> Dict[str, Any]:
    seats = [
        {"agent_id": seat.agent_id, "name": seat.name}
        for seat in payload.seats
    ]
    try:
        return _service().open_room(
            payload.title, seats, each=payload.each, cwd=payload.cwd
        )
    except ValueError as exc:
        raise _http_error(exc)


@router.get("")
def list_rooms() -> Dict[str, Any]:
    return {"rooms": _service().list_rooms()}


@router.get("/{room_id}")
def get_room(room_id: str) -> Dict[str, Any]:
    view = _service().view(room_id)
    if view is None:
        raise HTTPException(status_code=404, detail=f"room_not_found: {room_id}")
    return view


@router.get("/{room_id}/events")
def room_events(
    room_id: str, after_event_id: Optional[str] = None
) -> Dict[str, Any]:
    """增量读房间事件（after_event_id 之后；feed 读口）。"""
    try:
        return _service().events(room_id, after_event_id=after_event_id)
    except ValueError as exc:
        raise _http_error(exc)


@router.post("/{room_id}/say")
def say(room_id: str, payload: SayIn) -> Dict[str, Any]:
    try:
        return _service().say(room_id, payload.text, to=payload.to)
    except ValueError as exc:
        raise _http_error(exc)


@router.post("/{room_id}/tasks")
def add_task(room_id: str, payload: TaskAddIn) -> Dict[str, Any]:
    try:
        return _service().add_task(
            room_id,
            payload.title,
            details=payload.details,
            needs=payload.needs,
            task_id=payload.task_id,
            for_seat=payload.for_seat,
        )
    except ValueError as exc:
        raise _http_error(exc)


@router.post("/{room_id}/tasks/{task_id}/change")
def change_task(
    room_id: str, task_id: str, payload: TaskChangeIn
) -> Dict[str, Any]:
    try:
        return _service().change_task(
            room_id,
            task_id,
            payload.change,
            by=payload.by,
            on_rev=payload.on_rev,
            report=payload.report,
            made=payload.made,
        )
    except ValueError as exc:
        raise _http_error(exc)


@router.post("/{room_id}/pause")
def pause_room(room_id: str, payload: PausedIn) -> Dict[str, Any]:
    try:
        return _service().set_paused(room_id, payload.paused)
    except ValueError as exc:
        raise _http_error(exc)


@router.post("/{room_id}/trouble")
def trouble(room_id: str, payload: TroubleIn) -> Dict[str, Any]:
    try:
        return _service().trouble(
            room_id,
            payload.reason,
            seat_id=payload.seat_id,
            task_id=payload.task_id,
        )
    except ValueError as exc:
        raise _http_error(exc)


@router.get("/{room_id}/wakes")
def room_wakes(room_id: str) -> Dict[str, Any]:
    """待唤醒座位（人说话/@定向）与按最新群状态生成的唤醒正文。"""
    try:
        return _service().wakes(room_id)
    except ValueError as exc:
        raise _http_error(exc)


@router.post("/{room_id}/wakes/{seat_id}/ack")
def ack_room_wake(room_id: str, seat_id: str) -> Dict[str, Any]:
    """推进座位唤醒游标（投递失败不要调用：未读保留即回滚）。"""
    try:
        return _service().ack_wake(room_id, seat_id)
    except ValueError as exc:
        raise _http_error(exc)


@router.post("/{room_id}/afresh")
def afresh_room(room_id: str, payload: AfreshIn) -> Dict[str, Any]:
    """座位会话丢失换新（afresh）：清座位延续，下次派发重建上下文。"""
    try:
        return _service().afresh(room_id, payload.seat_id, reason=payload.reason)
    except ValueError as exc:
        raise _http_error(exc)


@router.post("/{room_id}/review")
def review_room(room_id: str, payload: ReviewIn) -> Dict[str, Any]:
    """成员整体复核（全部任务 done 后才可 finish 收口）。"""
    try:
        return _service().review(room_id, payload.seat_id, payload.summary)
    except ValueError as exc:
        raise _http_error(exc)


@router.post("/{room_id}/finish")
def finish(room_id: str) -> Dict[str, Any]:
    try:
        return _service().finish(room_id)
    except ValueError as exc:
        raise _http_error(exc)


@router.get("/{room_id}/next-offer")
def next_offer(
    room_id: str,
    offered: Optional[str] = None,
    named: Optional[str] = None,
) -> Dict[str, Any]:
    """确定性派活建议（``offered=t1:s1,t1:s2`` / ``named=t1`` 逗号列表）。"""
    offered_pairs = []
    for item in (offered or "").split(","):
        if ":" in item:
            tid, sid = item.split(":", 1)
            offered_pairs.append((tid.strip(), sid.strip()))
    named_list = [n.strip() for n in (named or "").split(",") if n.strip()]
    try:
        offer = _service().suggest_next(
            room_id, offered=offered_pairs, named=named_list
        )
    except ValueError as exc:
        raise _http_error(exc)
    return {"offer": offer}


__all__ = ["router"]
