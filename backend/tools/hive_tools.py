# ruff: noqa: UP006, UP007, UP035, UP045 — Python 3.8 兼容（win7 LTS）
"""对话侧（conductor）群协作工具（Agent Hive P1-2，2026-12-26）。

把 P1 群（room）底座（``backend/orchestration/hive/room_service.py``）暴露给
multi 模式 conductor：开群 / 看视图 / 加任务 / 变更任务状态 / 拿确定性派活
建议 / 发言 / 收口。

只由 ``backend/api/legacy_routes.py`` multi 块经 :func:`register_hive_tools`
动态注册（与 ``dispatch_subagents`` / ``send_message`` 同门；不进
``tool_bundles`` / ``ALL_BUILTIN_TOOL_NAMES``）。每个工具在 execute 时懒构造
:class:`HiveRoomService`（无状态包装，读全局数据库单例）。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from backend.domain.risk import RiskClass
from backend.orchestration.hive import room_scheduler
from backend.orchestration.hive.room_service import HiveRoomService
from backend.tools.base import BaseTool, ToolResult, ToolSchema

logger = logging.getLogger(__name__)

#: 群协作工具名（白名单追加用；与类声明同名）。
HIVE_ROOM_TOOL_NAMES = (
    "hive_room_open",
    "hive_room_view",
    "hive_room_add_task",
    "hive_room_task_change",
    "hive_room_next_offer",
    "hive_room_say",
    "hive_room_finish",
)

#: 群任务派发工具名（需要 dispatcher 绑定，单独注册）。
HIVE_DISPATCH_TOOL_NAME = "hive_room_dispatch_next"

_SUMMARY_MAX_TASKS = 30
_SUMMARY_MAX_MESSAGES = 5
_SUMMARY_LINE_MAX_CHARS = 160


def _clip(text: Any, limit: int = _SUMMARY_LINE_MAX_CHARS) -> str:
    return " ".join(str(text or "").split())[:limit]


def format_room_summary(view: Dict[str, Any]) -> str:
    """把 ``project_room`` 视图压成适合 LLM 读的紧凑文本（有界、纯函数）。"""
    room_id = str(view.get("room_id") or "")
    if view.get("finished"):
        state = "已收口"
    elif view.get("paused"):
        state = "已暂停"
    else:
        state = "进行中"
    head = f"群「{view.get('title') or '未命名群'}」(room_id={room_id}｜状态：{state}"
    if view.get("each"):
        head += "｜each 模式"
    head += ")"

    lines: List[str] = [head]
    seats = view.get("seats") or {}
    seat_order = view.get("seat_order") or []
    if seat_order:
        lines.append("成员：")
        for sid in seat_order:
            seat = seats.get(sid) or {}
            lines.append(
                f"- {sid} {seat.get('name', sid)}（{seat.get('agent_id', '?')}）"
            )

    tasks = view.get("tasks") or {}
    task_order = view.get("task_order") or []
    if task_order:
        counts: Dict[str, int] = {}
        for tid in task_order:
            st = str((tasks.get(tid) or {}).get("state") or "?")
            counts[st] = counts.get(st, 0) + 1
        counts_text = " / ".join(f"{k} {v}" for k, v in sorted(counts.items()))
        lines.append(f"任务板（{len(task_order)} 个：{counts_text}）：")
        for tid in task_order[:_SUMMARY_MAX_TASKS]:
            task = tasks.get(tid) or {}
            bits: List[str] = []
            if task.get("assignee"):
                bits.append(f"assigned {task['assignee']}")
            needs = task.get("needs") or []
            if needs:
                bits.append("needs " + ",".join(str(n) for n in needs))
            if task.get("for_seat"):
                bits.append(f"for {task['for_seat']}")
            tried = task.get("tried") or []
            if tried:
                bits.append("tried " + ",".join(str(t) for t in tried))
            bits.append(f"rev {task.get('rev')}")
            lines.append(
                f"- [{task.get('state', '?')}] {tid} {_clip(task.get('title'), 80)}"
                f"（{'｜'.join(bits)}）"
            )
        extra = len(task_order) - _SUMMARY_MAX_TASKS
        if extra > 0:
            lines.append(f"- …另有 {extra} 个任务")

    messages = view.get("messages") or []
    if messages:
        lines.append("最近发言：")
        for msg in messages[-_SUMMARY_MAX_MESSAGES:]:
            to = msg.get("to") or []
            to_part = f"（to {','.join(str(t) for t in to)}）" if to else ""
            lines.append(f"- {msg.get('by')}{to_part}：{_clip(msg.get('text'))}")
    troubles = view.get("troubles") or []
    if troubles:
        last = troubles[-1]
        lines.append(
            f"最近 trouble：{last.get('seat_id') or '?'}：{_clip(last.get('reason'))}"
        )
    return "\n".join(lines)


class _HiveToolBase(BaseTool):
    """群工具基类：懒构造 HiveRoomService。"""

    risk = RiskClass.WRITE_LOCAL

    def __init__(self, service: Optional[HiveRoomService] = None) -> None:
        super().__init__()
        self._service = service

    def _svc(self) -> HiveRoomService:
        if self._service is None:
            self._service = HiveRoomService()
        return self._service

    @staticmethod
    def _view_result(view: Dict[str, Any]) -> ToolResult:
        return ToolResult(
            success=True,
            content={
                "room_id": view.get("room_id"),
                "summary": format_room_summary(view),
            },
        )


class HiveRoomOpenTool(_HiveToolBase):
    """开群：标题 + 成员（agent_id 列表）。"""

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="hive_room_open",
            description=(
                "开一个群（room）：多个成员（agent 角色）围绕任务板协作。"
                "返回 room_id 与群视图摘要；后续用 hive_room_add_task / "
                "hive_room_task_change / hive_room_next_offer 推进。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "群要做什么（标题）"},
                    "seats": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 8,
                        "items": {
                            "type": "object",
                            "properties": {
                                "agent_id": {"type": "string"},
                                "name": {"type": "string"},
                            },
                            "required": ["agent_id"],
                        },
                        "description": "成员列表（agent 角色 id，如 researcher/writer）",
                    },
                    "each": {
                        "type": "boolean",
                        "description": "可选：each 模式（各想各的，互不可见）",
                    },
                    "cwd": {"type": "string", "description": "可选：群工作目录"},
                },
                "required": ["title", "seats"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        title = kwargs.get("title")
        seats = kwargs.get("seats")
        if not isinstance(seats, list) or not seats:
            return ToolResult(success=False, error="seats 至少需要一名成员")
        try:
            view = self._svc().open_room(
                str(title or ""),
                seats,
                each=bool(kwargs.get("each")),
                cwd=kwargs.get("cwd"),
            )
        except ValueError as exc:
            return ToolResult(success=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001 — 错误回传 conductor 决策
            return ToolResult(success=False, error=f"hive_room_open 失败: {exc}")
        return self._view_result(view)


class HiveRoomViewTool(_HiveToolBase):
    """查看群当前视图（投影摘要）。"""

    risk = RiskClass.READ

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="hive_room_view",
            description="查看群的当前视图摘要（成员 / 任务板 / 最近发言 / 状态）。",
            parameters={
                "type": "object",
                "properties": {"room_id": {"type": "string"}},
                "required": ["room_id"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        room_id = str(kwargs.get("room_id") or "").strip()
        if not room_id:
            return ToolResult(success=False, error="room_id 不可为空")
        try:
            view = self._svc().view(room_id)
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=f"hive_room_view 失败: {exc}")
        if view is None:
            return ToolResult(success=False, error=f"room_not_found: {room_id}")
        return self._view_result(view)


class HiveRoomAddTaskTool(_HiveToolBase):
    """把任务加到群任务板（可声明依赖 needs / 指定座位 for_seat）。"""

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="hive_room_add_task",
            description=(
                "给群任务板加一个任务。needs 声明依赖（必须引用已存在任务且不成环）；"
                "for_seat 指定只留给某座位（如 s1）。不传 task_id 时自动编号 tN。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "room_id": {"type": "string"},
                    "title": {"type": "string", "description": "任务标题（给人看）"},
                    "details": {
                        "type": "string",
                        "description": "任务细节（给做的人看）",
                    },
                    "needs": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：依赖的任务 id 列表",
                    },
                    "task_id": {"type": "string", "description": "可选：显式任务 id"},
                    "for_seat": {
                        "type": "string",
                        "description": "可选：只留给指定座位（s1..sN）",
                    },
                },
                "required": ["room_id", "title"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        room_id = str(kwargs.get("room_id") or "").strip()
        if not room_id:
            return ToolResult(success=False, error="room_id 不可为空")
        raw_needs = kwargs.get("needs")
        needs = raw_needs if isinstance(raw_needs, list) else None
        try:
            view = self._svc().add_task(
                room_id,
                str(kwargs.get("title") or ""),
                details=str(kwargs.get("details") or ""),
                needs=needs,
                task_id=kwargs.get("task_id"),
                for_seat=kwargs.get("for_seat"),
            )
        except ValueError as exc:
            return ToolResult(success=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001
            return ToolResult(
                success=False, error=f"hive_room_add_task 失败: {exc}"
            )
        return self._view_result(view)


class HiveRoomTaskChangeTool(_HiveToolBase):
    """变更群任务状态（open/doing/need/done；CAS 由投影按 on_rev 裁决）。"""

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="hive_room_task_change",
            description=(
                "变更群任务状态。change：open=未开始 / doing=进行中（by 传 seat:s1 "
                "可记归属）/ need=待补充信息 / done=完成（可附 report_summary 与 "
                "made 文件列表）。on_rev 传任务当前 rev（视图里的 rev 字段）做 CAS。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "room_id": {"type": "string"},
                    "task_id": {"type": "string"},
                    "change": {
                        "type": "string",
                        "enum": ["open", "doing", "need", "done"],
                    },
                    "on_rev": {
                        "type": "string",
                        "description": "可选：CAS 基线 rev",
                    },
                    "report_summary": {
                        "type": "string",
                        "description": "可选：done 时的一句话产出摘要",
                    },
                    "made": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：done 时产出的文件列表",
                    },
                    "by": {
                        "type": "string",
                        "description": "可选：谁改的（默认 user；座位用 seat:s1）",
                    },
                },
                "required": ["room_id", "task_id", "change"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        room_id = str(kwargs.get("room_id") or "").strip()
        task_id = str(kwargs.get("task_id") or "").strip()
        change = str(kwargs.get("change") or "").strip()
        if not room_id or not task_id:
            return ToolResult(success=False, error="room_id / task_id 不可为空")
        report = None
        summary = kwargs.get("report_summary")
        if isinstance(summary, str) and summary.strip():
            report = {"summary": summary}
        raw_made = kwargs.get("made")
        made = raw_made if isinstance(raw_made, list) else None
        try:
            view = self._svc().change_task(
                room_id,
                task_id,
                change,
                by=str(kwargs.get("by") or "user"),
                on_rev=kwargs.get("on_rev"),
                report=report,
                made=made,
            )
        except ValueError as exc:
            return ToolResult(success=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001
            return ToolResult(
                success=False, error=f"hive_room_task_change 失败: {exc}"
            )
        return self._view_result(view)


class HiveRoomNextOfferTool(_HiveToolBase):
    """确定性派活建议（offer / named / None）。"""

    risk = RiskClass.READ

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="hive_room_next_offer",
            description=(
                "获取下一个确定性派活建议：offer=把某就绪任务给某空闲座位看过一次；"
                'named=全员看过仍没人接，点名一次；None=暂无可派（都在忙/被暂停/'
                '已收口/无就绪任务）。offered 传已看过的 "task:seat" 列表（如 '
                '"t1:s1"），named 传已点名的 task 列表。'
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

    def execute(self, **kwargs: Any) -> ToolResult:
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
        try:
            offer = self._svc().suggest_next(
                room_id, offered=offered_pairs, named=named
            )
        except ValueError as exc:
            return ToolResult(success=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001
            return ToolResult(
                success=False, error=f"hive_room_next_offer 失败: {exc}"
            )
        return ToolResult(
            success=True, content={"room_id": room_id, "offer": offer}
        )


class HiveRoomSayTool(_HiveToolBase):
    """在群里发言（可 to 定向座位）。"""

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="hive_room_say",
            description="在群里说一句话（可 to 指定座位 s1..sN）。",
            parameters={
                "type": "object",
                "properties": {
                    "room_id": {"type": "string"},
                    "text": {"type": "string", "maxLength": 4000},
                    "to": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：定向座位列表",
                    },
                    "by": {
                        "type": "string",
                        "description": "可选：发言人（默认 conductor）",
                    },
                },
                "required": ["room_id", "text"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        room_id = str(kwargs.get("room_id") or "").strip()
        if not room_id:
            return ToolResult(success=False, error="room_id 不可为空")
        raw_to = kwargs.get("to")
        to = raw_to if isinstance(raw_to, list) else None
        try:
            view = self._svc().say(
                room_id,
                str(kwargs.get("text") or ""),
                by=str(kwargs.get("by") or "conductor"),
                to=to,
            )
        except ValueError as exc:
            return ToolResult(success=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=f"hive_room_say 失败: {exc}")
        return self._view_result(view)


class HiveRoomFinishTool(_HiveToolBase):
    """请求收口（仅全部任务 done 时生效）。"""

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="hive_room_finish",
            description=(
                "请求把群收口为 finished —— 仅当全部任务都是 done 时生效；"
                "否则被忽略（视图保持原状态）。收口后再加任务会作废旧收口。"
            ),
            parameters={
                "type": "object",
                "properties": {"room_id": {"type": "string"}},
                "required": ["room_id"],
            },
        )

    def execute(self, **kwargs: Any) -> ToolResult:
        room_id = str(kwargs.get("room_id") or "").strip()
        if not room_id:
            return ToolResult(success=False, error="room_id 不可为空")
        try:
            view = self._svc().finish(room_id)
        except ValueError as exc:
            return ToolResult(success=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001
            return ToolResult(success=False, error=f"hive_room_finish 失败: {exc}")
        return self._view_result(view)


def build_room_task_goal(
    view: Dict[str, Any], tid: str, seat_id: str, task: Dict[str, Any]
) -> str:
    """把群任务包成子代理 goal（含群名/座位/任务标题细节 + 产出约定）。"""
    seat = (view.get("seats") or {}).get(seat_id) or {}
    title = _clip(view.get("title"), 80) or "未命名群"
    return (
        f"【群「{title}」任务 {tid} · 座位 {seat_id}"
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


class HiveRoomDispatchNextTool(_HiveToolBase):
    """按确定性派活建议派一个群任务给子代理执行并回写任务板（async）。

    闭环：``suggest_next``（offer→named）→ ``change_task(doing, by=seat:<sid>)``
    （CAS on_rev）→ ``dispatcher.dispatch``（task_id=``room-<tid>`` 避开计划
    权威命名空间）→ 成功 ``change_task(done)`` 附产出摘要；失败
    ``trouble(seat_id, task_id)``（任务回 open、该座位记 tried → 下次建议
    自动换人）。
    """

    def __init__(
        self, dispatcher: Any, service: Optional[HiveRoomService] = None
    ) -> None:
        super().__init__(service)
        self._dispatcher = dispatcher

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
        try:
            started = svc.change_task(
                room_id,
                tid,
                "doing",
                by=f"seat:{seat_id}",
                on_rev=task.get("rev"),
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
        dispatch_id = f"room-{tid}"
        goal = build_room_task_goal(view, tid, seat_id, task)
        try:
            aggregated = await self._dispatcher.dispatch(
                [
                    {
                        "task_id": dispatch_id,
                        "agent_id": agent_id,
                        "goal": goal,
                    }
                ]
            )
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


#: 注册序（与 HIVE_ROOM_TOOL_NAMES 对齐）。
_HIVE_TOOL_CLASSES = (
    HiveRoomOpenTool,
    HiveRoomViewTool,
    HiveRoomAddTaskTool,
    HiveRoomTaskChangeTool,
    HiveRoomNextOfferTool,
    HiveRoomSayTool,
    HiveRoomFinishTool,
)


def register_hive_tools(agent: Any, dispatcher: Any = None) -> bool:
    """把群协作工具注册到 conductor 并补 profile 白名单（幂等）。

    registry 不可用返回 False；profile 不可写只影响 LLM 可见性（仍返回
    True）。``dispatcher`` 提供 ``dispatch`` 时额外注册异步派发工具
    ``hive_room_dispatch_next``。与 ``send_message`` 同款运行时动态注册。
    """
    registry = getattr(agent, "tool_registry", None)
    register = getattr(registry, "register", None)
    if not callable(register):
        return False
    names = list(HIVE_ROOM_TOOL_NAMES)
    tools: List[Any] = [tool_cls() for tool_cls in _HIVE_TOOL_CLASSES]
    if dispatcher is not None and callable(
        getattr(dispatcher, "dispatch", None)
    ):
        tools.append(HiveRoomDispatchNextTool(dispatcher))
        names.append(HIVE_DISPATCH_TOOL_NAME)
    try:
        for tool in tools:
            register(tool)
    except Exception as exc:  # noqa: BLE001 — 注册失败不阻塞聊天
        logger.warning("hive 工具注册失败（跳过）: %s", exc)
        return False
    profile = getattr(agent, "profile", None)
    if isinstance(profile, dict):
        profile_tools = profile.get("tools")
        if profile_tools is not None:
            try:
                missing = [n for n in names if n not in profile_tools]
                profile_tools.extend(missing)
            except Exception as exc:  # noqa: BLE001 — 白名单不可写则不补
                logger.debug("hive 工具白名单追加失败（忽略）: %s", exc)
    return True


__all__ = [
    "HIVE_DISPATCH_TOOL_NAME",
    "HIVE_ROOM_TOOL_NAMES",
    "HiveRoomAddTaskTool",
    "HiveRoomDispatchNextTool",
    "HiveRoomFinishTool",
    "HiveRoomNextOfferTool",
    "HiveRoomOpenTool",
    "HiveRoomSayTool",
    "HiveRoomTaskChangeTool",
    "HiveRoomViewTool",
    "build_room_task_goal",
    "format_room_summary",
    "pick_dispatch_summary",
    "register_hive_tools",
]
