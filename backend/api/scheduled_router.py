"""Scheduled tasks REST API.

Mount under ``/api/v1`` from ``backend/main.py``. Service dependency is injected
via a ``get_service`` callable so tests can supply an isolated instance with
mocked repos.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field

from backend.services.scheduler import SchedulerService, TaskNotFoundError, ValidationError

logger = logging.getLogger(__name__)


# ---------- request / response models ----------


class ScheduleIn(BaseModel):
    kind: Literal["once", "recurring"]
    at: Optional[int] = None
    cron: Optional[str] = None


class ScheduleOut(BaseModel):
    kind: Literal["once", "recurring"]
    at: Optional[int] = None
    cron: Optional[str] = None


class CreateTaskIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    type: Literal["once", "recurring"]
    schedule: ScheduleIn
    session_id: str = Field(min_length=1, max_length=64)
    content: str = Field(min_length=1, max_length=4000)
    enabled: bool = True
    max_runs: Optional[int] = Field(default=None, ge=1)
    mode: Literal["execute", "deliver"] = "execute"
    misfire_grace_ms: Optional[int] = Field(default=None, ge=0)
    misfire_on_miss: Optional[Literal["skip", "run_late", "expire"]] = None
    timezone: Optional[str] = Field(default=None, max_length=64)


class UpdateTaskIn(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    enabled: Optional[bool] = None
    type: Optional[Literal["once", "recurring"]] = None
    schedule: Optional[ScheduleIn] = None
    session_id: Optional[str] = Field(default=None, min_length=1, max_length=64)
    content: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    max_runs: Optional[int] = Field(default=None, ge=1)
    mode: Optional[Literal["execute", "deliver"]] = None
    misfire_grace_ms: Optional[int] = Field(default=None, ge=0)
    misfire_on_miss: Optional[Literal["skip", "run_late", "expire"]] = None
    timezone: Optional[str] = Field(default=None, max_length=64)

    class Config:
        extra = "forbid"


class AckNotificationsIn(BaseModel):
    """通知回执：把已展示的 outbox 条目标记为已投递。"""

    outbox_ids: List[str] = Field(default_factory=list)


class TaskOut(BaseModel):
    id: str
    name: str
    type: Literal["once", "recurring"]
    schedule: ScheduleOut
    session_id: str
    content: str
    enabled: bool
    created_at: int
    last_run: Optional[int] = None
    next_run: Optional[int] = None
    last_attempt: Optional[int] = None
    last_status: str = "never"
    last_error: Optional[str] = None
    run_count: int = 0
    max_runs: Optional[int] = None
    mode: Literal["execute", "deliver"] = "deliver"
    last_result_message_id: Optional[str] = None
    last_duration_ms: Optional[int] = None
    misfire_grace_ms: Optional[int] = None
    misfire_on_miss: Optional[str] = None
    timezone: Optional[str] = None
    pending_occurrence_run_id: Optional[str] = None
    pending_occurrence_scheduled_at: Optional[int] = None


def _task_to_dict(task: Any) -> Dict[str, Any]:
    return {
        "id": task.id,
        "name": task.name,
        "type": task.type,
        "schedule": dict(task.schedule),
        "session_id": task.session_id,
        "content": task.content,
        "enabled": task.enabled,
        "created_at": task.created_at,
        "last_run": task.last_run,
        "next_run": task.next_run,
        "last_attempt": getattr(task, "last_attempt", None),
        "last_status": getattr(task, "last_status", "never"),
        "last_error": getattr(task, "last_error", None),
        "run_count": getattr(task, "run_count", 0),
        "max_runs": getattr(task, "max_runs", None),
        "mode": getattr(task, "mode", "deliver"),
        "last_result_message_id": getattr(task, "last_result_message_id", None),
        "last_duration_ms": getattr(task, "last_duration_ms", None),
        "misfire_grace_ms": getattr(task, "misfire_grace_ms", None),
        "misfire_on_miss": getattr(task, "misfire_on_miss", None),
        "timezone": getattr(task, "timezone", None),
        "pending_occurrence_run_id": getattr(
            task, "pending_occurrence_run_id", None
        ),
        "pending_occurrence_scheduled_at": getattr(
            task, "pending_occurrence_scheduled_at", None
        ),
    }


def _schedule_in_to_dict(s: ScheduleIn) -> Dict[str, Any]:
    if s.kind == "once":
        if s.at is None:
            raise ValueError("'at' is required for one-shot tasks")
        return {"kind": "once", "at": s.at}
    if not s.cron:
        raise ValueError("'cron' is required for recurring tasks")
    return {"kind": "recurring", "cron": s.cron}


# ---------- router factory ----------


def build_router(get_service: Callable[[], SchedulerService | None]) -> APIRouter:
    router = APIRouter()

    def service_dep() -> SchedulerService:
        svc = get_service()
        if svc is None:
            raise HTTPException(status_code=503, detail="scheduler not initialised")
        return svc

    @router.get("/scheduled/health")
    def health() -> Dict[str, str]:
        return {"status": "ok"}

    @router.get("/scheduled/tasks", response_model=List[TaskOut])
    def list_tasks(svc: SchedulerService = Depends(service_dep)) -> List[Dict[str, Any]]:
        return [_task_to_dict(t) for t in svc.list_tasks()]

    @router.post("/scheduled/tasks", response_model=TaskOut, status_code=status.HTTP_201_CREATED)
    def create_task(
        payload: CreateTaskIn, svc: SchedulerService = Depends(service_dep)
    ) -> Dict[str, Any]:
        try:
            schedule_dict = _schedule_in_to_dict(payload.schedule)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            task = svc.add_task(
                name=payload.name,
                task_type=payload.type,
                schedule=schedule_dict,
                session_id=payload.session_id,
                content=payload.content,
                enabled=payload.enabled,
                max_runs=payload.max_runs,
                mode=payload.mode,
                misfire_grace_ms=payload.misfire_grace_ms,
                misfire_on_miss=payload.misfire_on_miss,
                timezone=payload.timezone,
            )
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return _task_to_dict(task)

    @router.patch("/scheduled/tasks/{task_id}", response_model=TaskOut)
    def update_task(
        task_id: str,
        payload: UpdateTaskIn,
        svc: SchedulerService = Depends(service_dep),
    ) -> Dict[str, Any]:
        changes: Dict[str, Any] = {}
        if payload.name is not None:
            changes["name"] = payload.name
        if payload.enabled is not None:
            changes["enabled"] = payload.enabled
        for field in (
            "type", "session_id", "content", "max_runs", "mode",
            "misfire_grace_ms", "misfire_on_miss", "timezone",
        ):
            value = getattr(payload, field)
            if value is not None:
                changes[field] = value
        if payload.schedule is not None:
            try:
                changes["schedule"] = _schedule_in_to_dict(payload.schedule)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            return _task_to_dict(svc.update_task(task_id, **changes))
        except TaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.delete(
        "/scheduled/tasks/{task_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        response_class=Response,
    )
    def delete_task(task_id: str, svc: SchedulerService = Depends(service_dep)) -> Response:
        try:
            svc.delete_task(task_id)
        except TaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.post("/scheduled/tasks/{task_id}/run", response_model=TaskOut)
    def run_task(task_id: str, svc: SchedulerService = Depends(service_dep)) -> Dict[str, Any]:
        try:
            svc.run_now(task_id)
        except ValidationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except TaskNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return _task_to_dict(svc.get_task(task_id))

    # ---------- evolution tasks(R17-B:固化/巡检等进化任务的手动触发面) ----------
    # evolution job 注册在 APScheduler 的 "evolution/<name>" 下,不在 JSON 持久化的
    # 用户任务表里,所以走不了上面的 /scheduled/tasks/{id}/run。

    @router.get("/scheduled/evolution/tasks")
    def list_evolution_tasks(svc: SchedulerService = Depends(service_dep)) -> Dict[str, Any]:
        runs = svc.get_evolution_runs()
        return {
            "tasks": [
                {"name": name, "job_id": f"evolution/{name}", "run": runs.get(name)}
                for name in svc.get_evolution_task_names()
            ]
        }

    @router.post("/scheduled/evolution/{name}/run", status_code=202)
    def run_evolution_task(
        name: str, svc: SchedulerService = Depends(service_dep)
    ) -> Dict[str, Any]:
        """异步启动进化任务：立即返回运行快照，进度经 GET tasks 轮询。

        同任务已在运行时不重复启动（started=false，幂等 attach 当前 run）。
        返回值的 result 统计在任务结束后才会出现在 run 快照里。
        """
        if name not in svc.get_evolution_task_names():
            raise HTTPException(
                status_code=404,
                detail={"type": "task_not_found", "message": f"evolution task '{name}' not registered"},
            )
        launched = svc.launch_evolution_task(name, trigger="manual")
        if launched is None:
            raise HTTPException(
                status_code=404,
                detail={"type": "task_not_found", "message": f"evolution task '{name}' not registered"},
            )
        return {
            "name": name,
            "ok": True,
            "started": bool(launched.get("started")),
            "run": launched.get("run"),
        }

    @router.post("/scheduled/evolution/{name}/cancel")
    def cancel_evolution_task(
        name: str, svc: SchedulerService = Depends(service_dep)
    ) -> Dict[str, Any]:
        """请求取消正在运行的进化任务（协作式，幂等）。

        只置注册表取消标志，任务在阶段边界 / LLM 组间响应；
        未在运行时 ``cancelled=false``，快照原样返回。
        """
        if name not in svc.get_evolution_task_names():
            raise HTTPException(
                status_code=404,
                detail={"type": "task_not_found", "message": f"evolution task '{name}' not registered"},
            )
        snapshot = svc.cancel_evolution_task(name)
        cancelled = bool(
            snapshot
            and snapshot.get("state") == "running"
            and snapshot.get("cancel_requested")
        )
        return {"name": name, "ok": True, "cancelled": cancelled, "run": snapshot}

    # ---------- desktop notifications (2026-11-05) ----------
    # Electron 主进程每 15s 轮询本端点,把排空的通知转成 OS 通知。
    # 两类来源共用同一个消费节奏:定时任务触发/失败 + 待办提醒。

    # ---------- doctor 只读诊断（TEC v2 G7） ----------
    # 回答"为什么没跑"：聚合 scheduler 内存态 + outbox 未投递统计。

    @router.get("/scheduled/doctor")
    def scheduled_doctor() -> Dict[str, Any]:
        """只读诊断快照（TEC v2 G7）。

        不触发任何执行、不修改状态。聚合：
        - scheduler 启动状态、executor 注入状态
        - 任务总数/启用数/禁用数、APScheduler 作业数
        - 最近 misfire 跳过列表（环形缓冲 50 条）
        - 最近 SQL 认领失败列表（环形缓冲 50 条）
        - 接下来 24h 内将 fire 的任务
        - outbox 总未投递数 + 按 kind 分组计数

        不返回 prompt / content 等任务载荷。
        """
        from backend.services import scheduler_doctor

        return scheduler_doctor.get_snapshot()

    # ---------- leader lease（Phase 3 多实例调度） ----------

    @router.get("/scheduled/leader")
    def scheduled_leader() -> Dict[str, Any]:
        """调度 leader 租约状态（只读诊断，Phase 3）。

        follower 返回 ``is_holder=false`` 并附带当前持主与到期时间；
        leader 崩溃后租约过期（TTL 90s）即允许 follower 接管。
        """
        from backend.services.leader_lease import get_leader_lease

        return {"lease": get_leader_lease().current_holder()}

    # ---------- ledger runs（TEC v2 B2 读取面） ----------
    # 查询 task_run_ledger 表的历史运行记录，供前端展示与排查。

    @router.get("/scheduled/occurrences")
    def list_occurrences(
        task_id: Optional[str] = None,
        limit: int = 50,
    ) -> Dict[str, Any]:
        """查询定时任务槽位账本（Phase 1 occurrence ledger）。

        每个计划触发槽位一行：status（claimed/running/completed/failed/
        missed/skipped/unknown）、attempt、scheduled_at（epoch ms）、error。
        失败退避重试沿用同一 run_id，仅 attempt 递增。
        """
        limit = max(1, min(int(limit), 200))
        service = get_service()
        if service is None:
            return {"occurrences": [], "count": 0}
        items = service.list_occurrences(task_id=task_id, limit=limit)
        return {"occurrences": items, "count": len(items)}

    @router.get("/scheduled/runs")
    def list_runs(
        limit: int = 50,
        task_kind: Optional[str] = None,
        state: Optional[str] = None,
    ) -> Dict[str, Any]:
        """查询 task_run_ledger 最近运行记录（TEC v2 B2）。

        返回字段：
        - ``runs``：脱敏后的运行记录列表（error 截断 + 载荷泄漏检测）
        - ``count``：本次返回的记录数

        Query 参数：
        - ``limit``：最大返回条数（上限 200）
        - ``task_kind``：按任务来源过滤（scheduled/off_peak/evolution/goal/background_task）
        - ``state``：按状态过滤（running/completed/failed/cancelled）
        """
        from backend.services.scheduler_doctor import sanitize_run_record
        from backend.services.task_core import TaskKind, TaskState
        from backend.services.task_core.run_ledger import get_task_run_ledger

        ledger = get_task_run_ledger()
        if ledger is None:
            raise HTTPException(status_code=503, detail="ledger not initialized")

        kind_enum: Optional[TaskKind] = None
        state_enum: Optional[TaskState] = None
        if task_kind:
            try:
                kind_enum = TaskKind(task_kind)
            except ValueError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"invalid task_kind: {task_kind}",
                ) from exc
        if state:
            try:
                state_enum = TaskState(state)
            except ValueError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"invalid state: {state}",
                ) from exc

        records = ledger.list_recent(
            limit=min(limit, 200), task_kind=kind_enum, state=state_enum
        )
        return {
            "runs": [sanitize_run_record(r) for r in records],
            "count": len(records),
        }

    @router.get("/scheduled/notifications/pending")
    def drain_pending_notifications(
        quiet_hours_enabled: bool = False,
        quiet_hours_start: int = 22,
        quiet_hours_end: int = 8,
    ) -> Dict[str, Any]:
        # 局部导入：notification_outbox / quiet_hours 依赖数据层，
        # 避免模块加载顺序耦合。
        from backend.services.notification_outbox import (
            ORCH_RUN_KINDS,
            PROJECT_HEALTH_KIND,
            TODO_REMINDER_KIND,
            drain_outbox,
        )
        from backend.services.quiet_hours import resolve_quiet_hours

        # TEC v2 (G4)：定时任务通知迁入持久化 outbox，按 kind 分桶拉取。
        # 拉取 ≠ 消费 —— Electron 显示后回执 ack 才写 delivered_at，
        # 后端重启不会吞掉未展示的通知（at-least-once）。
        #
        # 单次 drain 后按 kind 分区 —— drain_outbox 不会 mark delivered，
        # 多次调用会返回重叠的行集，导致 Electron 端重复显示 OS 通知
        # (HIGH-1) 并挤占 50 条 drain 预算 (HIGH-2)。
        # X2：按 kind 均分单轮投递预算（单类 ≤20），避免某类积压挤占其它类。
        # X2：todo_reminder / project_health / orch_run_* 三路进程内 deque 也已
        # 迁入 outbox —— 端点不再单独排空任何进程内队列，全部按 kind 分桶。
        outbox_items = drain_outbox(per_kind_limit=20, limit=100)
        scheduled_items = [
            item for item in outbox_items if item.get("kind") == "scheduled_task"
        ]
        # v56 A6：goal_progress（G13 进度提醒）与 goal 终态同属目标桶 ——
        # 此前它漏出 named_kinds，被错误塞进 background_tasks 桶。
        from backend.services.notification_outbox import GOAL_PROGRESS_KIND

        goal_items = [
            item
            for item in outbox_items
            if item.get("kind") in ("goal", GOAL_PROGRESS_KIND)
        ]
        # Phase 1: 闲时任务终态通知独立成桶，Electron 有独立开关（不再混入后台桶）。
        off_peak_items = [
            item for item in outbox_items if item.get("kind") == "off_peak_task"
        ]
        todo_items = [
            item for item in outbox_items if item.get("kind") == TODO_REMINDER_KIND
        ]
        # 2026-11-14 M1 / X2: 项目健康告警（逾期 / 阻塞）
        project_health_items = [
            item for item in outbox_items if item.get("kind") == PROJECT_HEALTH_KIND
        ]
        # 2026-11-23 M4.3a / X2: 编排 run 终态 / 等待审批通知
        orch_run_items = [
            item for item in outbox_items if item.get("kind") in ORCH_RUN_KINDS
        ]
        named_kinds = {
            "scheduled_task",
            "goal",
            "off_peak_task",
            TODO_REMINDER_KIND,
            PROJECT_HEALTH_KIND,
        } | set(ORCH_RUN_KINDS)
        named_kinds.add(GOAL_PROGRESS_KIND)
        background_items = [
            item for item in outbox_items if item.get("kind") not in named_kinds
        ]
        # X2：夜间静默从 Electron 下沉为后端共享策略 —— 后端只按本机时钟
        # 标注「当前是否静默」，启用与否和窗口参数由客户端查询参数传入；
        # Electron 优先信任此标注，本地时钟判断仅作旧后端兜底。
        quiet_hours = resolve_quiet_hours(
            enabled=quiet_hours_enabled,
            start_hour=quiet_hours_start,
            end_hour=quiet_hours_end,
        )
        return {
            "scheduled_tasks": scheduled_items,
            "todo_reminders": todo_items,
            # 后台 Bash 任务 + 手动进化任务终态（kind: background_task / evolution_task）
            "background_tasks": background_items,
            # 闲时目标终态（kind: goal）
            "goal_notifications": goal_items,
            # 闲时任务终态（kind: off_peak_task）
            "off_peak_tasks": off_peak_items,
            "project_health": project_health_items,
            "orch_runs": orch_run_items,
            "quiet_hours": quiet_hours,
        }

    @router.get("/scheduled/notifications/history")
    def list_notification_history(
        kind: Optional[str] = None,
        limit: int = 50,
        outbox_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """查询被覆盖的 outbox 通知历史（X2，排障用；最新在前）。

        确定性 id 覆盖时，旧行归档到 ``notification_outbox_history``
        （保留最近 200 行）。可按 ``kind`` / ``outbox_id`` 过滤。
        """
        from backend.services.notification_outbox import list_history

        items = list_history(kind=kind, limit=limit, outbox_id=outbox_id)
        return {"items": items, "count": len(items)}

    @router.post("/scheduled/notifications/ack")
    def ack_notifications(payload: AckNotificationsIn) -> Dict[str, Any]:
        """回执：标记已展示的通知（写 ``delivered_at``）。

        outbox 语义是 at-least-once：不 ack 的通知会在下次轮询时重投，
        所以消费方拉取后必须回执（即便某条因无标题而跳过展示）。
        """
        from backend.services.notification_outbox import mark_delivered

        return {"acknowledged": mark_delivered(payload.outbox_ids)}

    return router
