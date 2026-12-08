"""Hybrid reminder scheduler for the personal todolist.

Two mechanisms (spec §6.2):

- a **periodic scan** every 15 minutes that refreshes urgency and fires the
  24 h / 1 h / overdue reminders;
- a **precise one-shot** ``DateTrigger`` at ``due_at - 5 min`` for todos inside
  the last hour.

The 24 h and 1 h reminders are one-shot per todo: the ``reminder_*_fired``
latches in the ``todos`` table are what stop a todo from being re-announced on
every scan. Overdue reminders have no column to latch on, so they are
throttled in memory to once an hour per todo — a restart may repeat one, which
is acceptable.

Delivery is **not** this module's job. X2 起通知写入持久化
``notification_outbox``（kind: ``todo_reminder``），Electron 通过
``GET /api/v1/scheduled/notifications/pending`` 拉取 + ack 回执；
``get_pending_notifications()`` 保留旧的"排空"语义（拉取即标记已投递）
供遗留调用方使用。每次触发带 ref（``{todo_id}:{档位}``）—— 同一待办同一
档位重复触发幂等覆盖，不同档位/不同待办各自独立成行。未投递行按
``MAX_PENDING_NOTIFICATIONS`` 裁剪，复刻原进程内 deque 的 bounded 语义。
"""
from __future__ import annotations

import hashlib
import logging
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from backend.services.notification_outbox import (
    TODO_REMINDER_KIND,
    drain_outbox,
    mark_delivered,
    prune_undelivered_kind,
    push_todo_reminder_notification,
)
from backend.services.todo_service import Todo, TodoService
from backend.utils.timezones import utc_now

logger = logging.getLogger(__name__)

#: How often the periodic scan runs (spec §6.2).
SCAN_INTERVAL_MINUTES = 15

#: Precise trigger fires this long before ``due_at``.
PRECISE_LEAD_MINUTES = 5

#: An overdue todo is re-announced at most this often (no DB latch exists).
OVERDUE_REPEAT_HOURS = 1

#: Undrained notifications are capped so a missing consumer cannot leak memory.
MAX_PENDING_NOTIFICATIONS = 100

#: Startup one-shot scan delay. The brief's verbatim ``DateTrigger(run_date=
#: datetime.now())`` fires immediately and APScheduler removes the one-shot
#: job from the store within ms — ``start()`` then racing ``get_jobs()`` in
#: a test drops the id from the assertion. Half a second still reads as
#: "at startup" (the app takes many seconds to boot) and stays well inside
#: the 5-second deadline of ``test_start_runs_immediate_scan``.
STARTUP_SCAN_DELAY_SECONDS = 0.5


class TodoReminderScheduler:
    """Hybrid reminder scheduler for todos.

    TEC M4.1: when ``scheduler_service`` is provided, jobs are registered on
    the shared ``SchedulerService`` BackgroundScheduler instead of a private
    one. This consolidates all periodic/one-shot scheduling into a single
    scheduler thread. When ``scheduler_service`` is ``None`` (legacy/tests),
    a private ``BackgroundScheduler`` is created for backward compatibility.
    """

    def __init__(
        self,
        todo_service: TodoService,
        scheduler_service: Any = None,
    ) -> None:
        self.todo_service = todo_service
        self._scheduler_service = scheduler_service
        # Private scheduler only when no shared service is provided.
        if scheduler_service is None:
            self.scheduler = BackgroundScheduler(daemon=True)
        else:
            self.scheduler = None  # type: ignore[assignment]
        self._precise_job_ids: Dict[int, str] = {}
        self._lock = threading.Lock()
        # {todo_id: datetime} — last time an overdue reminder was announced.
        self._overdue_notified_at: Dict[int, datetime] = {}

    # ------------------------------------------------------------------ #
    # Lifecycle — both methods guard ``self.scheduler.running`` so
    # ``stop()`` is idempotent on a never-started instance. Matches the
    # pattern in ``backend/services/scheduler.py:382-392``.
    # ------------------------------------------------------------------ #

    def start(self) -> None:
        """Register the periodic and startup scans, then start the scheduler."""
        if self._scheduler_service is not None:
            # TEC M4.1: register on the shared SchedulerService.
            svc = self._scheduler_service
            svc.add_interval_job(
                self._periodic_scan,
                minutes=SCAN_INTERVAL_MINUTES,
                job_id="todo_periodic_scan",
            )
            svc.add_oneshot_job(
                self._periodic_scan,
                run_date=datetime.now()
                + timedelta(seconds=STARTUP_SCAN_DELAY_SECONDS),
                job_id="todo_startup_scan",
            )
            logger.info(
                "TodoReminderScheduler registered on shared SchedulerService "
                "(%d-min scan)",
                SCAN_INTERVAL_MINUTES,
            )
            return

        if self.scheduler.running:
            return
        self.scheduler.add_job(
            self._periodic_scan,
            IntervalTrigger(minutes=SCAN_INTERVAL_MINUTES),
            id="todo_periodic_scan",
            replace_existing=True,
        )
        # Scan once at startup so a todo that came due while the app was
        # closed is not left waiting a full interval. The delay keeps the
        # one-shot job visible to ``get_jobs()`` after ``start()`` returns —
        # an immediate ``DateTrigger(run_date=datetime.now())`` fires and is
        # removed from the store within ms, making startup-job assertions
        # racy in tests.
        self.scheduler.add_job(
            self._periodic_scan,
            DateTrigger(
                run_date=datetime.now()
                + timedelta(seconds=STARTUP_SCAN_DELAY_SECONDS)
            ),
            id="todo_startup_scan",
            replace_existing=True,
        )
        self.scheduler.start()
        logger.info(
            "TodoReminderScheduler started (%d-min scan)", SCAN_INTERVAL_MINUTES
        )

    def stop(self) -> None:
        """Shut the scheduler down without waiting for running jobs."""
        if self._scheduler_service is not None:
            # TEC M4.1: remove our jobs from the shared scheduler.
            svc = self._scheduler_service
            svc.remove_shared_job("todo_periodic_scan")
            svc.remove_shared_job("todo_startup_scan")
            for job_id in self._precise_job_ids.values():
                svc.remove_shared_job(job_id)
            self._precise_job_ids.clear()
            return
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    # ------------------------------------------------------------------ #
    # Scan
    # ------------------------------------------------------------------ #

    def _periodic_scan(self) -> None:
        """Refresh urgency, then fire every reminder that is due."""
        self.todo_service.refresh_effective_urgency()
        now = datetime.now()

        # 24 h reminders
        for todo in self.todo_service.get_unfired_24h_reminders():
            hours = self._hours_until(todo, now)
            self._send_notification(
                title="📋 待办提醒",
                body=f"「{todo.title}」将在 {hours} 小时后到期",
                urgency="normal",
                ref_id=f"{todo.id}:24h",
            )
            self.todo_service.mark_24h_fired(todo.id)

        # 1 h reminders (register precise trigger so the 5-min-before one
        # fires as well, even if no further scan covers that hour)
        for todo in self.todo_service.get_unfired_1h_reminders():
            minutes = self._minutes_until(todo, now)
            self._send_notification(
                title="⚠️ 待办即将到期",
                body=f"「{todo.title}」将在 {minutes} 分钟后到期",
                urgency="urgent",
                ref_id=f"{todo.id}:1h",
            )
            self.todo_service.mark_1h_fired(todo.id)
            self._register_precise_trigger(todo)

        # Overdue — no DB latch exists; throttle in memory.
        overdue = self.todo_service.get_overdue_todos()
        if overdue:
            self._prune_overdue_claims(now)
        for todo in overdue:
            if not self._claim_overdue_announcement(todo.id, now):
                continue
            hours = self._hours_overdue(todo, now)
            self._send_notification(
                title="❌ 待办已逾期",
                body=f"「{todo.title}」已过期 {hours} 小时",
                urgency="critical",
                ref_id=f"{todo.id}:overdue",
            )

        # 自定义提醒档位（阶段 1b）：配置了 reminder_offsets 的待办按档位触发。
        self._fire_custom_reminders(now)

    def _fire_custom_reminders(self, now: datetime) -> None:
        """按用户自定义档位（分钟偏移）触发提醒，每档只触发一次。"""
        for todo in self.todo_service.get_custom_reminder_candidates():
            due_at = self._due_at(todo)
            fired = set(self.todo_service.get_fired_reminder_offsets(todo.id))
            for offset in todo.reminder_offsets:
                if offset in fired:
                    continue
                fire_time = due_at - timedelta(minutes=offset)
                if now < fire_time:
                    continue
                minutes = max(0, int((due_at - now).total_seconds() // 60))
                if minutes >= 24 * 60:
                    horizon = f"{minutes // (24 * 60)} 天"
                elif minutes >= 60:
                    horizon = f"{minutes // 60} 小时"
                else:
                    horizon = f"{minutes} 分钟"
                self._send_notification(
                    title="🔔 待办提醒",
                    body=f"「{todo.title}」将在 {horizon} 后到期",
                    urgency="normal",
                    ref_id=f"{todo.id}:offset{offset}",
                )
                self.todo_service.mark_custom_reminder_fired(todo.id, offset)

    # ------------------------------------------------------------------ #
    # Time arithmetic
    # ------------------------------------------------------------------ #

    @staticmethod
    def _due_at(todo: Todo) -> datetime:
        return datetime.fromisoformat(todo.due_at)

    @classmethod
    def _hours_until(cls, todo: Todo, now: datetime) -> int:
        return max(0, int((cls._due_at(todo) - now).total_seconds() // 3600))

    @classmethod
    def _minutes_until(cls, todo: Todo, now: datetime) -> int:
        return max(0, int((cls._due_at(todo) - now).total_seconds() // 60))

    @classmethod
    def _hours_overdue(cls, todo: Todo, now: datetime) -> int:
        return max(0, int((now - cls._due_at(todo)).total_seconds() // 3600))

    # ------------------------------------------------------------------ #
    # Overdue throttle
    # ------------------------------------------------------------------ #

    def _prune_overdue_claims(self, now: datetime) -> None:
        """Drop claims older than the repeat window (keeps the map bounded)."""
        cutoff = now - timedelta(hours=OVERDUE_REPEAT_HOURS)
        with self._lock:
            for todo_id in [
                k for k, v in self._overdue_notified_at.items() if v <= cutoff
            ]:
                del self._overdue_notified_at[todo_id]

    def _claim_overdue_announcement(self, todo_id: int, now: datetime) -> bool:
        """Record and return whether this overdue todo may be announced now.

        Idempotent inside the repeat window: a todo announced once within
        ``OVERDUE_REPEAT_HOURS`` returns ``False`` on every subsequent call
        in that window. Entries older than the window are removed by
        ``_prune_overdue_claims`` so the map tracks live todos, not every
        id ever seen.
        """
        with self._lock:
            if todo_id in self._overdue_notified_at:
                return False
            self._overdue_notified_at[todo_id] = now
            return True

    # ------------------------------------------------------------------ #
    # Precise trigger
    # ------------------------------------------------------------------ #

    def _register_precise_trigger(self, todo: Todo) -> None:
        """Schedule the one-shot 5-minutes-before reminder for ``todo``."""
        if not todo.due_at:
            return
        trigger_time = datetime.fromisoformat(todo.due_at) - timedelta(
            minutes=PRECISE_LEAD_MINUTES
        )
        if trigger_time <= datetime.now():
            trigger_time = datetime.now() + timedelta(seconds=10)

        job_id = f"todo_precise_{todo.id}"
        if self._scheduler_service is not None:
            self._scheduler_service.add_oneshot_job(
                lambda: self._fire_precise_reminder(todo.id),
                run_date=trigger_time,
                job_id=job_id,
            )
        else:
            self.scheduler.add_job(
                lambda: self._fire_precise_reminder(todo.id),
                DateTrigger(run_date=trigger_time),
                id=job_id,
                replace_existing=True,
            )
        self._precise_job_ids[todo.id] = job_id

    def _fire_precise_reminder(self, todo_id: int) -> None:
        """Fire the precise reminder if the todo is still outstanding."""
        todo = self.todo_service.get_todo(todo_id)
        if todo is not None and todo.status in ("pending", "in_progress"):
            self._send_notification(
                title="⏰ 待办紧急",
                body=f"「{todo.title}」即将到期！",
                urgency="critical",
                ref_id=f"{todo.id}:precise",
            )
        self._precise_job_ids.pop(todo_id, None)

    # ------------------------------------------------------------------ #
    # Notification queue
    # ------------------------------------------------------------------ #

    def _send_notification(
        self,
        title: str,
        body: str,
        urgency: str,
        ref_id: Optional[str] = None,
    ) -> None:
        """写入一条待办提醒通知（持久化 outbox，kind: todo_reminder）。

        ``ref_id`` 缺省时用 ``sha1("{title}|{body}")[:16]`` 兜底 —— 无实体
        锚点的通知（测试/杂项）彼此独立，不互相覆盖。
        """
        if ref_id is None:
            digest = hashlib.sha1(f"{title}|{body}".encode()).hexdigest()[:16]
            ref = f"misc:{digest}"
        else:
            ref = ref_id
        payload: Dict[str, Any] = {
            "kind": TODO_REMINDER_KIND,
            "ref_id": ref,
            "title": title,
            "body": body,
            "urgency": urgency,
            "created_at": utc_now().isoformat(),
        }
        push_todo_reminder_notification(ref, payload)
        # 复刻原 deque maxlen：仅裁剪未投递行，已投递历史不受影响。
        prune_undelivered_kind(TODO_REMINDER_KIND, MAX_PENDING_NOTIFICATIONS)

    def get_pending_notifications(self) -> List[Dict[str, Any]]:
        """Drain and return every queued notification (legacy 语义).

        拉取后标记已投递；正常消费方走 pending 端点 + ack 回执。
        """
        items = drain_outbox(
            kind=TODO_REMINDER_KIND, limit=MAX_PENDING_NOTIFICATIONS
        )
        if items:
            mark_delivered([str(item["outbox_id"]) for item in items])
        return items


# ---------- process-wide singleton ----------

_global_scheduler: Optional[TodoReminderScheduler] = None


def get_todo_reminder_scheduler() -> Optional[TodoReminderScheduler]:
    """Return the process-wide scheduler if it has been initialised."""
    return _global_scheduler


def init_todo_reminder_scheduler(
    todo_service: TodoService,
    scheduler_service: Any = None,
) -> TodoReminderScheduler:
    """Initialise and start the global reminder scheduler.

    TEC M4.1: pass ``scheduler_service`` to register jobs on the shared
    APScheduler instance instead of a private one.
    """
    global _global_scheduler
    _global_scheduler = TodoReminderScheduler(todo_service, scheduler_service)
    _global_scheduler.start()
    return _global_scheduler
