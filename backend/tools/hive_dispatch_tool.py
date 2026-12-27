# ruff: noqa: UP006, UP007, UP035, UP045 — Python 3.8 兼容（win7 LTS）
"""群任务派发工具（Agent Hive P1-3/P1-4，2026-12-26）。

``hive_room_dispatch_next``：按确定性派活建议选任务与座位 → 标记 doing
（CAS on_rev，附 ``dispatch_id``）→ 派子代理执行 → 成功回写 done（摘要
report 优先）/ 失败或异常 trouble 放回换座；座位会话延续（座位
``last_dispatch_id`` 已完成 → 下次派发带 ``followup_of`` 继承子代理历史）。

从 ``backend/tools/hive_tools.py`` 拆出（800 行架构棘轮）；由
``register_hive_tools(agent, dispatcher)`` 在 dispatcher 可用时注册。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from backend.domain.risk import RiskClass
from backend.orchestration.hive import room_scheduler
from backend.orchestration.hive.room_service import HiveRoomService
from backend.tools.base import BaseTool, ToolResult, ToolSchema

logger = logging.getLogger(__name__)

#: 群任务派发工具名（需要 dispatcher 绑定，单独注册）。
HIVE_DISPATCH_TOOL_NAME = "hive_room_dispatch_next"


def _clip(text: Any, limit: int = 160) -> str:
    return " ".join(str(text or "").split())[:limit]


def build_room_task_goal(
    view: Dict[str, Any], tid: str, seat_id: str, task: Dict[str, Any]
) -> str:
    """把群任务包成子代理 goal（上下文块 + 任务 + 产出约定）。

    上下文块（按顺序前置，缺省不出现）：

    - 【座位重启（afresh)】：该座位上一个 dispatch 被 afresh 重置（会话丢失）
      时，列出群最近 ≤5 条发言重建上下文；
    - 【上游任务结果】：``needs`` 中已 done 任务的 ``report.summary``（依赖
      从"执行顺序"升级为"信息流"；each 合成任务靠它拿到各成员结论）；
    - 【座位在此前产出】：该座位（assignee==seat_id）最近 ≤3 个 done 任务的
      summary —— 来自事件投影，跨 run/进程天然延续。
    """
    seat = (view.get("seats") or {}).get(seat_id) or {}
    title = _clip(view.get("title"), 80) or "未命名群"
    tasks = view.get("tasks") or {}
    blocks: List[str] = []

    if seat.get("afresh_event") and not seat.get("last_dispatch_id"):
        recent = view.get("messages") or []
        quote = "\n".join(
            f"- {m.get('by')}：{_clip(m.get('text'), 120)}" for m in recent[-5:]
        )
        blocks.append(
            "【座位重启（afresh）】你此前在该座位的会话上下文已丢失；"
            "以下为群最近发言，请据此重新建立上下文"
            + (f"：\n{quote}" if quote else "。")
            + "\n\n"
        )

    upstream_lines: List[str] = []
    for need_id in [str(n) for n in (task.get("needs") or [])]:
        dep = tasks.get(need_id)
        if not isinstance(dep, dict) or dep.get("state") != "done":
            continue
        report = dep.get("report") if isinstance(dep.get("report"), dict) else {}
        summary = str((report or {}).get("summary") or "").strip()
        if not summary:
            continue
        upstream_lines.append(
            f"- {need_id}（座位 {dep.get('assignee') or '?'}）：{_clip(summary, 200)}"
        )
    if upstream_lines:
        blocks.append(
            "【上游任务结果（可直接引用，无需重复执行）】\n"
            + "\n".join(upstream_lines)
            + "\n\n"
        )

    own_lines: List[str] = []
    for other_id in reversed(view.get("task_order") or []):
        if other_id == tid:
            continue
        other = tasks.get(other_id)
        if not isinstance(other, dict):
            continue
        if other.get("assignee") != seat_id or other.get("state") != "done":
            continue
        report = other.get("report") if isinstance(other.get("report"), dict) else {}
        summary = str((report or {}).get("summary") or "").strip()
        if not summary:
            continue
        own_lines.append(f"- {other_id}：{_clip(summary, 160)}")
        if len(own_lines) >= 3:
            break
    if own_lines:
        blocks.append(
            f"【你（座位 {seat_id} {seat.get('name', seat_id)}）在本群此前的产出"
            "（可延续引用）】\n" + "\n".join(own_lines) + "\n\n"
        )

    return (
        "".join(blocks)
        + f"【群「{title}」任务 {tid} · 座位 {seat_id}"
        f"（{seat.get('name', seat_id)}/{seat.get('agent_id', '?')}）】\n"
        f"{task.get('title') or ''}\n"
        f"{task.get('details') or ''}\n\n"
        "完成标准：在最终回复里第一行给出结论摘要（≤200 字）；"
        "这是群协作任务，只完成本任务，不要代做其他任务。"
    )


def pick_dispatch_summary(state: Any, aggregated: Any = "") -> str:
    """从 dispatch 后的子任务状态挑产出摘要：report 优先 → output → 聚合文本。"""
    reports = getattr(state, "reports", None) or []
    if reports and isinstance(reports[-1], dict):
        text = str(reports[-1].get("summary") or "").strip()
        if text:
            return text[:1000]
    out = getattr(state, "output", None)
    text = " ".join(str(out or "").split())
    if not text:
        text = " ".join(str(aggregated or "").split())
    return (text[:300] or "（无摘要）")


class HiveRoomDispatchNextTool(BaseTool):
    """按确定性派活建议派一个群任务给子代理执行并回写任务板（async）。

    闭环：``suggest_next``（offer→named）→ ``change_task(doing, by=seat:<sid>)``
    （CAS on_rev）→ ``dispatcher.dispatch``（task_id=``room-<tid>`` 避开计划
    权威命名空间）→ 成功 ``change_task(done)`` 附产出摘要；失败
    ``trouble(seat_id, task_id)``（任务回 open、该座位记 tried → 下次建议
    自动换人）。
    """

    risk = RiskClass.WRITE_LOCAL

    def __init__(
        self, dispatcher: Any, service: Optional[HiveRoomService] = None
    ) -> None:
        super().__init__()
        self._dispatcher = dispatcher
        self._service = service

    def _svc(self) -> HiveRoomService:
        if self._service is None:
            self._service = HiveRoomService()
        return self._service

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name=HIVE_DISPATCH_TOOL_NAME,
            description=(
                "按群任务板的确定性派活建议选出一个就绪任务与空闲座位，标记 doing "
                "并派对应角色的子代理执行；成功回写 done（附产出摘要），失败写 "
                "trouble（任务放回、该座位记 tried，下次建议会换人）。"
                "offered/named 语义同 hive_room_next_offer。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "room_id": {"type": "string"},
                    "offered": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": '可选：已看过的 "t1:s1" 列表',
                    },
                    "named": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：已点名的 task 列表",
                    },
                },
                "required": ["room_id"],
            },
        )

    async def execute(self, **kwargs: Any) -> ToolResult:  # noqa: PLR0911
        from backend.tools.hive_tools import format_room_summary

        room_id = str(kwargs.get("room_id") or "").strip()
        if not room_id:
            return ToolResult(success=False, error="room_id 不可为空")
        offered_pairs = []
        for item in kwargs.get("offered") or []:
            text = str(item)
            if ":" in text:
                tid, sid = text.split(":", 1)
                offered_pairs.append((tid.strip(), sid.strip()))
        named = [str(n) for n in (kwargs.get("named") or []) if str(n)]
        svc = self._svc()
        try:
            view = svc.view(room_id)
        except Exception as exc:  # noqa: BLE001
            return ToolResult(
                success=False, error=f"hive_room_dispatch_next 失败: {exc}"
            )
        if view is None:
            return ToolResult(success=False, error=f"room_not_found: {room_id}")
        offer = room_scheduler.suggest_next(
            view, offered=offered_pairs, named=named
        )
        if offer is None:
            return ToolResult(
                success=True,
                content={
                    "room_id": room_id,
                    "offer": None,
                    "outcome": "none",
                    "reason": room_scheduler.no_offer_reason(
                        view, offered=offered_pairs, named=named
                    ),
                    "summary": format_room_summary(view),
                },
            )
        tid = offer["task_id"]
        seat_id = offer["seat_id"]
        task = (view.get("tasks") or {}).get(tid) or {}
        seat = (view.get("seats") or {}).get(seat_id) or {}
        agent_id = str(seat.get("agent_id") or "")
        if not agent_id:
            return ToolResult(
                success=False, error=f"unknown_seat: 座位 {seat_id} 缺 agent_id"
            )
        dispatch_id = f"room-{tid}-{str(task.get('rev') or 'e0')}"
        # 唤醒 ack 基线 = 派发开始时的群 rev：游标只推进到此刻，运行期间新到
        # 的发言仍算未读（下次仍待唤醒），不会被 done 后的 ack 吞掉。
        wake_basis = view.get("rev")
        try:
            started = svc.change_task(
                room_id,
                tid,
                "doing",
                by=f"seat:{seat_id}",
                on_rev=task.get("rev"),
                dispatch_id=dispatch_id,
            )
        except ValueError as exc:
            return ToolResult(success=False, error=str(exc))
        cur = (started.get("tasks") or {}).get(tid) or {}
        if cur.get("state") != "doing" or cur.get("assignee") != seat_id:
            return ToolResult(
                success=True,
                content={
                    "room_id": room_id,
                    "offer": offer,
                    "outcome": "conflict",
                    "summary": format_room_summary(started),
                },
            )
        goal = build_room_task_goal(view, tid, seat_id, task)
        # 座位会话延续（M4b 简化）：该座位上一次 dispatch 已完成 → followup 继承历史。
        prev_dispatch = seat.get("last_dispatch_id")
        followup_of = None
        if prev_dispatch and prev_dispatch != dispatch_id:
            states = getattr(self._dispatcher, "_states", None)
            prev_state = (
                states.get(prev_dispatch) if isinstance(states, dict) else None
            )
            if getattr(prev_state, "status", None) == "done":
                followup_of = prev_dispatch
        task_payload: Dict[str, Any] = {
            "task_id": dispatch_id,
            "agent_id": agent_id,
            "goal": goal,
        }
        if followup_of:
            task_payload["followup_of"] = followup_of
        try:
            aggregated = await self._dispatcher.dispatch([task_payload])
        except Exception as exc:  # noqa: BLE001 — dispatch 层异常：任务放回
            latest = self._safe_trouble(
                svc, room_id, f"dispatch 失败: {exc}", seat_id, tid
            )
            return ToolResult(
                success=True,
                content={
                    "room_id": room_id,
                    "offer": offer,
                    "outcome": "error",
                    "error": str(exc)[:200],
                    "summary": format_room_summary(latest or started),
                },
            )
        state = None
        states = getattr(self._dispatcher, "_states", None)
        if isinstance(states, dict):
            state = states.get(dispatch_id)
        status = getattr(state, "status", None)
        if status == "done":
            summary_text = pick_dispatch_summary(state, aggregated)
            latest = svc.change_task(
                room_id,
                tid,
                "done",
                by=f"seat:{seat_id}",
                report={"summary": summary_text},
            )
            # 唤醒送达 → 游标推进到派发开始时的 rev（失败路径不 ack：未读
            # 保留 = 回滚）；派发期间新到的消息仍待唤醒。
            try:
                svc.ack_wake(room_id, seat_id, event_id=wake_basis or None)
            except Exception as exc:  # noqa: BLE001 — ack 失败不影响主结果
                logger.debug(
                    "wake ack 失败 room=%s seat=%s: %s", room_id, seat_id, exc
                )
            return ToolResult(
                success=True,
                content={
                    "room_id": room_id,
                    "offer": offer,
                    "outcome": "done",
                    "output_summary": summary_text,
                    "summary": format_room_summary(latest),
                },
            )
        error_text = str(
            getattr(state, "error", None) or "子代理未完成任务"
        )
        latest = self._safe_trouble(
            svc, room_id, error_text, seat_id, tid, by=f"seat:{seat_id}"
        )
        return ToolResult(
            success=True,
            content={
                "room_id": room_id,
                "offer": offer,
                "outcome": "trouble",
                "error": error_text[:200],
                "summary": format_room_summary(latest or started),
            },
        )

    @staticmethod
    def _safe_trouble(
        svc: HiveRoomService,
        room_id: str,
        reason: str,
        seat_id: str,
        tid: str,
        by: str = "room_runner",
    ) -> Optional[Dict[str, Any]]:
        try:
            return svc.trouble(
                room_id,
                str(reason)[:200] or "子代理失败",
                seat_id=seat_id,
                task_id=tid,
                by=by,
            )
        except Exception as exc:  # noqa: BLE001 — trouble 回写失败不掩盖主结果
            logger.warning("hive trouble 回写失败 room=%s task=%s: %s", room_id, tid, exc)
            return None


__all__ = [
    "HIVE_DISPATCH_TOOL_NAME",
    "HiveRoomDispatchNextTool",
    "build_room_task_goal",
    "pick_dispatch_summary",
]
