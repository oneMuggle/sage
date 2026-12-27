# ruff: noqa: UP006, UP007, UP035, UP045 — Python 3.8 兼容（win7 LTS）
"""群服务（Agent Hive P1，2026-12-26）：命令面 + 查询 + 派活建议。

命令面（都经 ``HiveRoomStore.append_event`` 落事件，返回最新投影 view）：

- ``open_room``：开群（open + seat 事件；座位 ``s1..sN``，中文主题命名）；
- ``say`` / ``add_task`` / ``change_task`` / ``set_paused`` / ``trouble`` / ``finish``；
- ``view``：events → :func:`project_room`（事件表是唯一真源）；
- ``suggest_next``：委托 :mod:`room_scheduler`（确定性派活建议）。

校验错误一律 ``ValueError``（API 层映射 400）；未知房间 ``ValueError("room_not_found: ...")``
（``view`` 例外：未知房间返回 None，供 API 映射 404）。
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Dict, List, Optional

from backend.orchestration.hive import room_scheduler
from backend.orchestration.hive.room_names import name_seats
from backend.orchestration.hive.room_projection import TASK_STATES, project_room
from backend.orchestration.hive.room_store import HiveRoomStore

logger = logging.getLogger(__name__)

#: 群成员数量上限。
MAX_ROOM_SEATS = 8

#: 任务 id 合法形状（与 dispatcher 的 `_TASK_ID_RE` 同口径；上限 60 留出
#: each 副本 `-sN` 后缀空间）。显式 task_id 不合规直接拒绝 —— 否则 dispatcher
#: 会静默改名导致派发态查找错位。
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,59}$")

#: 发言 / 任务细节 / 汇报摘要的字符上限（防事件体膨胀）。
SAY_MAX_CHARS = 4000
DETAILS_MAX_CHARS = 4000
REPORT_SUMMARY_MAX_CHARS = 1000
REPORT_ITEM_MAX_CHARS = 200
REPORT_ITEMS_MAX = 12
TROUBLE_REASON_MAX_CHARS = 500


class HiveRoomService:
    """群协作命令面（对标 dsh-Go rooms 主机逻辑 —— 只做确定性的事）。"""

    def __init__(self, store: Optional[HiveRoomStore] = None) -> None:
        self._store = store or HiveRoomStore()

    # ------------------------------------------------------------------ 查询

    def view(self, room_id: str) -> Optional[Dict[str, Any]]:
        """房间当前投影视图；房间不存在返回 None。"""
        if self._store.get_room(room_id) is None:
            return None
        view = project_room(self._store.list_events(room_id))
        view["room_id"] = room_id
        return view

    def list_rooms(self, limit: int = 100) -> List[Dict[str, Any]]:
        return self._store.list_rooms(limit=limit)

    def events(
        self, room_id: str, after_event_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """增量读房间事件（feed 读口：``after_event_id`` 之后）。"""
        self._require_room(room_id)
        events = self._store.list_events(room_id, after_event_id=after_event_id)
        return {"room_id": room_id, "events": events, "count": len(events)}

    def suggest_next(
        self,
        room_id: str,
        offered: Optional[Any] = None,
        named: Optional[Any] = None,
    ) -> Optional[Dict[str, str]]:
        """当前房间的派活建议（纯函数规则见 room_scheduler）。"""
        view = self._require_view(room_id)
        return room_scheduler.suggest_next(view, offered=offered, named=named)

    # ------------------------------------------------------------------ 命令

    def open_room(
        self,
        title: str,
        seats: List[Dict[str, Any]],
        each: bool = False,
        cwd: Optional[str] = None,
        by: str = "user",
    ) -> Dict[str, Any]:
        """开群：建 room 行 + open 事件 + 每个成员的 seat 事件。"""
        title_text = str(title or "").strip() or "未命名群"
        specs: List[Dict[str, str]] = []
        for raw in seats or []:
            if not isinstance(raw, dict):
                continue
            agent_id = str(raw.get("agent_id") or "").strip()
            if not agent_id:
                continue
            specs.append(
                {
                    "agent_id": agent_id,
                    "name": str(raw.get("name") or "").strip(),
                }
            )
        if not specs:
            raise ValueError("至少需要一名成员（seats[].agent_id）")
        if len(specs) > MAX_ROOM_SEATS:
            raise ValueError(f"成员数量上限 {MAX_ROOM_SEATS}")
        room = self._store.create_room(title=title_text, cwd=cwd, each=bool(each))
        room_id = room["room_id"]
        self._store.append_event(
            room_id,
            "open",
            by,
            {"title": title_text, "cwd": cwd, "each": bool(each)},
        )
        generated = iter(
            name_seats(
                len(specs), existing=[s["name"] for s in specs if s["name"]]
            )
        )
        for idx, spec in enumerate(specs, start=1):
            seat_id = f"s{idx}"
            name = spec["name"] or next(generated, f"蜂{idx}")
            self._store.append_event(
                room_id,
                "seat",
                by,
                {"seat_id": seat_id, "name": name, "agent_id": spec["agent_id"]},
            )
        return self.view(room_id) or {}

    def say(
        self,
        room_id: str,
        text: str,
        by: str = "user",
        to: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """发言（可 @ 定向座位）。"""
        self._require_room(room_id)
        content = str(text or "").strip()
        if not content:
            raise ValueError("say 文本不可为空")
        content = content[:SAY_MAX_CHARS]
        to_list = [str(t) for t in (to or []) if str(t)]
        self._store.append_event(room_id, "say", by, {"text": content, "to": to_list})
        return self.view(room_id) or {}

    def add_task(  # noqa: PLR0911 — 校验逐条早退可读性更好
        self,
        room_id: str,
        title: str,
        details: str = "",
        needs: Optional[List[str]] = None,
        task_id: Optional[str] = None,
        for_seat: Optional[str] = None,
        by: str = "user",
    ) -> Dict[str, Any]:
        """加任务到群任务板（needs 必须引用已存在任务且不成环）。

        ``each`` 群（各想各的）：自动展开为每座位一份任务副本
        （``{tid}-{sid}``，for_seat 锁定、成员作答互不可见）+ 一份合成任务
        （id=``tid``，needs=全部副本、for_seat=第一个座位，标题 ``合成：...``）；
        each 群不接受显式 ``for_seat``。
        """
        self._require_room(room_id)
        title_text = str(title or "").strip()
        if not title_text:
            raise ValueError("task title 不可为空")
        view = self._require_view(room_id)
        need_list = [str(n) for n in (needs or []) if str(n)]
        for n in need_list:
            if n not in view["tasks"]:
                raise ValueError(f"unknown_needs: 依赖任务不存在 {n}")
        tid = str(task_id or "").strip()
        if tid:
            if tid in view["tasks"]:
                raise ValueError(f"task_exists: 任务 {tid} 已存在")
        else:
            idx = 1
            while f"t{idx}" in view["tasks"]:
                idx += 1
            tid = f"t{idx}"
        if not _TASK_ID_RE.fullmatch(tid):
            raise ValueError(
                f"invalid_task_id: {tid!r}（仅允许 [A-Za-z0-9][A-Za-z0-9_-]{{0,59}}）"
            )
        if tid in need_list:
            raise ValueError("依赖成环: 任务不能依赖自己")
        if for_seat and str(for_seat) not in view["seats"]:
            raise ValueError(f"unknown_seat: 座位 {for_seat} 不存在")
        if need_list:
            self._check_deps_acyclic(view, tid, need_list)
        details_text = str(details or "")[:DETAILS_MAX_CHARS]
        if view.get("each"):
            if for_seat:
                raise ValueError(
                    "each 模式不支持 for_seat（每座位各一份，自动按座位展开）"
                )
            self._add_each_task(
                room_id, view, tid, title_text, details_text, need_list, by
            )
            new_view = self.view(room_id) or {}
            self._sync_finished_flags(room_id, new_view)
            return new_view
        payload: Dict[str, Any] = {
            "task_id": tid,
            "title": title_text[:200],
            "details": details_text,
            "needs": need_list,
        }
        if for_seat:
            payload["for_seat"] = str(for_seat)
        self._store.append_event(room_id, "add", by, payload)
        new_view = self.view(room_id) or {}
        self._sync_finished_flags(room_id, new_view)
        return new_view

    def _add_each_task(
        self,
        room_id: str,
        view: Dict[str, Any],
        tid: str,
        title_text: str,
        details_text: str,
        need_list: List[str],
        by: str,
    ) -> None:
        """each 模式展开：每座位一份副本（互不可见）+ 一份合成任务（第一人）。"""
        seat_ids = [str(s) for s in (view.get("seat_order") or [])]
        if not seat_ids:
            raise ValueError("each 群没有座位")
        for sid in seat_ids:
            copy_id = f"{tid}-{sid}"
            if copy_id in view["tasks"]:
                raise ValueError(f"task_exists: 任务 {copy_id} 已存在")
        for sid in seat_ids:
            self._store.append_event(
                room_id,
                "add",
                by,
                {
                    "task_id": f"{tid}-{sid}",
                    "title": title_text[:200],
                    "details": details_text,
                    "needs": list(need_list),
                    "for_seat": sid,
                },
            )
        synthesis_note = (
            "\n（each 模式合成任务：各成员独立作答的结论已作为上游；"
            "请汇总并给出最终结论）"
        )
        self._store.append_event(
            room_id,
            "add",
            by,
            {
                "task_id": tid,
                "title": ("合成：" + title_text)[:200],
                "details": (details_text + synthesis_note)[:DETAILS_MAX_CHARS],
                "needs": [f"{tid}-{sid}" for sid in seat_ids] + list(need_list),
                "for_seat": seat_ids[0],
            },
        )

    def change_task(  # noqa: PLR0911 — 校验逐条早退可读性更好
        self,
        room_id: str,
        task_id: str,
        change: str,
        by: str = "user",
        on_rev: Optional[str] = None,
        report: Optional[Dict[str, Any]] = None,
        made: Optional[List[str]] = None,
        dispatch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """任务状态变更（open/doing/need/done）；CAS 由投影按 ``on_rev`` 裁决。

        ``dispatch_id``（可选）：doing 变更记录的派发 id —— 投影据此更新该座位
        ``last_dispatch_id``（座位会话延续用）。
        """
        self._require_room(room_id)
        view = self._require_view(room_id)
        tid = str(task_id or "").strip()
        if tid not in view["tasks"]:
            raise ValueError(f"task_not_found: 任务 {tid} 不存在")
        if change not in TASK_STATES:
            raise ValueError(
                f"invalid_change: {change!r}（可选 {' | '.join(TASK_STATES)}）"
            )
        payload: Dict[str, Any] = {"task_id": tid, "change": change}
        if dispatch_id:
            payload["dispatch_id"] = str(dispatch_id)[:120]
        if isinstance(report, dict):
            summary = str(report.get("summary") or "").strip()[
                :REPORT_SUMMARY_MAX_CHARS
            ]
            if summary:
                cleaned: Dict[str, Any] = {"summary": summary}
                checks = report.get("checks")
                if isinstance(checks, list):
                    cleaned["checks"] = [
                        str(c)[:REPORT_ITEM_MAX_CHARS] for c in checks
                    ][:REPORT_ITEMS_MAX]
                remaining = report.get("remaining")
                if isinstance(remaining, list):
                    cleaned["remaining"] = [
                        str(r)[:REPORT_ITEM_MAX_CHARS] for r in remaining
                    ][:REPORT_ITEMS_MAX]
                payload["report"] = cleaned
        if isinstance(made, list):
            payload["made"] = [str(m) for m in made][:REPORT_ITEMS_MAX]
        self._store.append_event(
            room_id,
            "task",
            by,
            payload,
            on_rev=str(on_rev) if on_rev else None,
        )
        new_view = self.view(room_id) or {}
        self._sync_finished_flags(room_id, new_view)
        return new_view

    def set_paused(
        self, room_id: str, paused: bool, by: str = "user"
    ) -> Dict[str, Any]:
        """整群暂停 / 继续（人停任一成员 → 整个群停住的群级开关）。"""
        self._require_room(room_id)
        self._store.append_event(
            room_id, "paused", by, {"paused": bool(paused)}
        )
        return self.view(room_id) or {}

    def trouble(
        self,
        room_id: str,
        reason: str,
        seat_id: Optional[str] = None,
        task_id: Optional[str] = None,
        by: str = "user",
    ) -> Dict[str, Any]:
        """成员做不下去：写 trouble（seat 记 tried；doing 中的任务放回 open）。"""
        self._require_room(room_id)
        text = str(reason or "").strip()[:TROUBLE_REASON_MAX_CHARS]
        if not text:
            raise ValueError("reason 不可为空")
        payload: Dict[str, Any] = {"reason": text}
        if seat_id:
            payload["seat_id"] = str(seat_id)
        if task_id:
            payload["task_id"] = str(task_id)
        self._store.append_event(room_id, "trouble", by, payload)
        new_view = self.view(room_id) or {}
        self._sync_finished_flags(room_id, new_view)
        return new_view

    def wakes(self, room_id: str) -> Dict[str, Any]:
        """待唤醒座位 + 唤醒正文（正文按当前最新群状态生成）。"""
        view = self._require_view(room_id)
        told = self._store.get_wake_cursors(room_id)
        wakes = room_scheduler.pending_wakes(view, told)
        for wake in wakes:
            wake["wake_text"] = room_scheduler.build_wake_text(
                view, wake["seat_id"], told.get(wake["seat_id"])
            )
        return {"room_id": room_id, "rev": view.get("rev"), "wakes": wakes}

    def ack_wake(
        self, room_id: str, seat_id: str, event_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """推进座位唤醒游标（默认到当前 rev）。

        投递失败（trouble/error）的调用方**不**调用本方法 —— 游标不动即
        回滚本批未读，下次仍是待唤醒。
        """
        view = self._require_view(room_id)
        sid = str(seat_id or "").strip()
        if sid not in view["seats"]:
            raise ValueError(f"unknown_seat: 座位 {sid} 不存在")
        cursor = str(event_id or view.get("rev") or "")
        self._store.set_wake_cursor(room_id, sid, cursor or None)
        return {"room_id": room_id, "seat_id": sid, "told_event_id": cursor}

    def afresh(
        self, room_id: str, seat_id: str, reason: str = "", by: str = "user"
    ) -> Dict[str, Any]:
        """座位会话丢失换新（afresh）：清座位延续（last_dispatch_id）并记事件。

        此后该座位下一次派发的 goal 会附带群最近发言重建上下文。
        """
        self._require_room(room_id)
        view = self._require_view(room_id)
        sid = str(seat_id or "").strip()
        if sid not in view["seats"]:
            raise ValueError(f"unknown_seat: 座位 {sid} 不存在")
        payload: Dict[str, Any] = {"seat_id": sid}
        text = str(reason or "").strip()[:200]
        if text:
            payload["reason"] = text
        self._store.append_event(room_id, "afresh", by, payload)
        return self.view(room_id) or {}

    def review(
        self,
        room_id: str,
        seat_id: str,
        summary: str,
        by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """成员整体复核：写 ``review`` 事件（全部任务 done 后才能让 finish 收口）。"""
        self._require_room(room_id)
        view = self._require_view(room_id)
        sid = str(seat_id or "").strip()
        if sid not in view["seats"]:
            raise ValueError(f"unknown_seat: 座位 {sid} 不存在")
        text = str(summary or "").strip()[:500]
        if not text:
            raise ValueError("review summary 不可为空")
        self._store.append_event(
            room_id, "review", by or f"seat:{sid}", {"seat_id": sid, "summary": text}
        )
        new_view = self.view(room_id) or {}
        self._sync_finished_flags(room_id, new_view)
        return new_view

    def finish(self, room_id: str, by: str = "user") -> Dict[str, Any]:
        """请求收口：全部任务 done 且整体复核完成时投影置 finished（否则忽略）。"""
        self._require_room(room_id)
        self._store.append_event(room_id, "finished", by, {"by": by})
        new_view = self.view(room_id) or {}
        self._sync_finished_flags(room_id, new_view)
        return new_view

    # ------------------------------------------------------------------ 内部

    def _require_room(self, room_id: str) -> Dict[str, Any]:
        room = self._store.get_room(room_id)
        if room is None:
            raise ValueError(f"room_not_found: {room_id}")
        return room

    def _require_view(self, room_id: str) -> Dict[str, Any]:
        view = self.view(room_id)
        if view is None:
            raise ValueError(f"room_not_found: {room_id}")
        return view

    @staticmethod
    def _check_deps_acyclic(
        view: Dict[str, Any], new_task_id: str, needs: List[str]
    ) -> None:
        from backend.orchestration.topology import (
            DependencyCycleError,
            build_waves,
        )

        deps: Dict[str, List[str]] = {}
        for tid, task in view["tasks"].items():
            deps[tid] = [
                str(n) for n in (task.get("needs") or []) if n in view["tasks"]
            ]
        deps[new_task_id] = list(needs)
        try:
            build_waves(list(deps.keys()), deps)
        except DependencyCycleError as exc:
            raise ValueError(
                "任务依赖成环: " + " -> ".join(getattr(exc, "cycle", []) or [])
            ) from exc

    def _sync_finished_flags(self, room_id: str, view: Dict[str, Any]) -> None:
        """把投影的 finished 状态同步到 hive_rooms.status/finished_at。"""
        try:
            row = self._store.get_room(room_id) or {}
            if view.get("finished"):
                if row.get("status") != "finished":
                    self._store.update_room_flags(
                        room_id,
                        status="finished",
                        finished_at=int(time.time() * 1000),
                    )
            elif row.get("status") == "finished":
                self._store.update_room_flags(
                    room_id, status="open", clear_finished=True
                )
        except Exception as exc:  # noqa: BLE001 — 物化列同步失败不影响事件真源
            logger.debug("hive room flags 同步失败 room=%s: %s", room_id, exc)


__all__ = ["HiveRoomService"]
