"""APScheduler wrapper for Phase 8 scheduled tasks.

Persistence: SQLite ``scheduled_tasks`` table via
:class:`ScheduledTaskRepository` when a :class:`Database` is supplied. Legacy
JSON (``${SAGE_USER_DATA_DIR}/scheduled_tasks.json`` in packaged mode, else
``backend/data/scheduled_tasks.json``) is still honoured when no ``db`` is
passed, and is imported once on the first SQLite-backed startup.
Concurrent write safety: a single ``threading.Lock`` guards the in-memory task
map; SQLite access serialises on the shared ``_SQLITE_LOCK``.
Failure mode: per-job exceptions are logged and never raised to the
scheduler loop, so a bad task cannot kill the scheduler.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import socket
import threading
import time
import uuid
from collections import deque
from contextlib import suppress
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Deque, Dict, List, Literal, Optional

if TYPE_CHECKING:
    from backend.scheduler.evolution import BaseEvolutionTask

try:  # pragma: no cover — py3.11+ runtime branch
    from datetime import (
        UTC as _UTC,  # type: ignore[attr-defined]  # py38: guarded (ImportError fallback below)
    )
except ImportError:  # py3.10 fallback
    from datetime import timedelta

    _UTC = timezone(timedelta(0))

from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from croniter import croniter

from backend.data.scheduled_occurrence_repository import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_MISSED,
    STATUS_SKIPPED,
    ScheduledOccurrenceRepository,
    make_run_id,
)
from backend.domain.scheduler import (
    DEFAULT_MISFIRE_POLICY,
    MisfirePolicy,
    RunOutcome,
    ScheduledTask,
    ScheduledTaskNotFoundError,
    ScheduledTaskValidationError,
    TaskRunner,
)
from backend.services.cron_time import next_cron_ms
from backend.services.occurrence_retention import (
    PRUNE_JOB_ID,
    OccurrenceRetentionPolicy,
    load_policy,
)
from backend.services.scheduler_repository import ScheduledTaskRepository
from backend.utils.timezones import (
    is_valid_timezone,
    local_timezone,
    resolve_timezone,
    utc_now,
)

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1

# TEC M0.4：定时任务的 SQL 认领租约。定时任务是一次阻塞式执行（无心跳
# 机会），租约要覆盖最长的单次执行；进程崩溃后认领残留由
# ``task_recovery`` 在租约过期后回收。
SCHEDULED_TASK_CLAIM_LEASE_SECONDS = 900

# TEC M4.3：瞬态失败指数退避参数。
# ``_consecutive_failures`` 内存计数器跟踪每个任务的连续失败次数，
# 每次成功执行后清零。超过 ``RETRY_MAX_ATTEMPTS`` 后 recurring 任务被禁用。
RETRY_BASE_MS = 30_000       # 30s
RETRY_CAP_MS = 900_000       # 15min
RETRY_MAX_ATTEMPTS = 5

#: S1：leader 周期性从 SQLite 重读任务定义，感知 follower 的增删改。
TASK_SYNC_INTERVAL_SECONDS = 5.0

#: S4：执行期间续约认领租约的间隔（租约本身 900s）。
CLAIM_HEARTBEAT_INTERVAL_SECONDS = 60.0

#: S3：整点任务（minute=0 且 hour=*）的稳定抖动窗口。
STAGGER_WINDOW_MS = 300_000

#: S3：启动期 run_late 补跑的间隔，避免多任务同时开跑。
STARTUP_CATCH_UP_SPACING_MS = 5_000

#: S2：单个任务一次折叠审计最多统计的漏槽数（防止极端脏数据）。
MISFIRE_FOLD_LIMIT = 1_000

#: 本进程世代（S1/G1 用于区分"重启前遗留"与"本进程执行"）。
BOOT_ID = f"{socket.gethostname()}:{uuid.uuid4().hex[:8]}"


def _compute_backoff(attempt: int) -> int:
    """指数退避 + 25% 抖动。

    ``attempt`` 从 0 开始（第一次重试），返回毫秒数。
    """
    delay = min(RETRY_BASE_MS * (2 ** max(0, attempt)), RETRY_CAP_MS)
    jitter = random.randint(0, max(1, delay // 4))
    return delay + jitter


def _notify_goal_watcher_task_succeeded(task_id: str) -> None:
    """G25：定时任务成功 → 事件条件 watcher 提前触发（fail-open）。"""
    try:
        from backend.services.goal_condition_watcher import notify_task_succeeded

        notify_task_succeeded(task_id)
    except Exception:  # noqa: BLE001 — watcher 通知不得影响任务记录
        logger.debug("goal condition watcher notify failed (ignored)", exc_info=True)


def _run_evolution_task(
    name: str, task: Any, trigger: str = "scheduled", run_id: str = ""
) -> Optional[Dict[str, Any]]:
    """进化任务执行包装（定义见 backend.scheduler.evolution_runner）。

    延迟导入：services 模块加载时不拖入 scheduler 包（含 evolution 任务类）。
    """
    from backend.scheduler.evolution_runner import run_evolution_task

    return run_evolution_task(name, task, trigger=trigger, run_id=run_id)

#: TEC v2 (G4)：桌面通知已迁入持久化 outbox，不再有内存队列需要限长。
#: 原 ``MAX_PENDING_NOTIFICATIONS`` 常量随内存队列一并移除。

#: TEC v2 (G7)：诊断环形缓冲容量（misfire 跳过 / 认领失败各保留最近 N 条）。
DOCTOR_LOG_CAPACITY = 50


TaskNotFoundError = ScheduledTaskNotFoundError
ValidationError = ScheduledTaskValidationError

__all__ = [
    "DEFAULT_MISFIRE_POLICY",
    "DOCTOR_LOG_CAPACITY",
    "MisfirePolicy",
    "RETRY_BASE_MS",
    "RETRY_CAP_MS",
    "RETRY_MAX_ATTEMPTS",
    "RunOutcome",
    "SCHEMA_VERSION",
    "ScheduledTask",
    "SchedulerService",
    "TaskNotFoundError",
    "TaskRunner",
    "ValidationError",
    "_compute_backoff",
    "get_scheduler_service",
    "init_scheduler_service",
]


def _epoch_ms_to_dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=_UTC)


class SchedulerService:
    """APScheduler-backed scheduler with JSON persistence.

    The service is safe to instantiate once per process. ``start()`` is
    idempotent; ``shutdown()`` is idempotent and tolerates double calls.
    """

    def __init__(
        self,
        store_path: Path,
        message_repo: Any,
        session_repo: Any,
        db: Any = None,
        misfire_policy: Optional[MisfirePolicy] = None,
        retention_policy: Optional[OccurrenceRetentionPolicy] = None,
    ) -> None:
        self._store_path = Path(store_path)
        self._message_repo = message_repo
        self._session_repo = session_repo
        # RLock：_schedule_job 在持锁路径（update/sync）中可能触发
        # _record_oneshot_missed / _record_run，普通 Lock 会自锁死。
        self._lock = threading.RLock()
        self._tasks: Dict[str, ScheduledTask] = {}
        self._running = set()
        # TEC M4：misfire 策略（全局，不持久化）。
        self._misfire_policy = misfire_policy or DEFAULT_MISFIRE_POLICY
        # S10：occurrence 账本保留策略（env 可配；构造时读一次）。
        self._retention_policy = retention_policy or load_policy()
        # TEC M4.3：内存态连续失败计数器（task_id -> count），成功时清零。
        self._consecutive_failures: Dict[str, int] = {}
        # TEC v2 (G4)：定时任务通知已迁入持久化 outbox（notification_outbox.py），
        # 进程重启后未投递的通知不再丢失。原内存队列 `_pending_notifications` 已删除。
        # TEC v2 (G7)：诊断环形缓冲 —— 记录 misfire 跳过与认领失败，
        # 供 ``GET /scheduled/doctor`` 回答"为什么没跑"。
        self._misfire_log: Deque[Dict[str, Any]] = deque(maxlen=DOCTOR_LOG_CAPACITY)
        self._claim_failures: Deque[Dict[str, Any]] = deque(maxlen=DOCTOR_LOG_CAPACITY)
        # 显式设置本地时区, 让 cron/interval 触发时间与日志、趋势图一致
        # (2026-11-03). 不设置时 APScheduler 用其内部默认 (系统本地),
        # 但行为依赖 tzlocal 是否可用, 显式传入更稳.
        self._scheduler = BackgroundScheduler(daemon=True, timezone=local_timezone())
        # APScheduler 的 shutdown() 之后实例不可复用；失主降级 → 重新接管时
        # 需要重建 scheduler 并重新登记作业。
        self._scheduler_shutdown = False
        self._evolution_tasks: Dict[str, "BaseEvolutionTask"] = {}  # noqa: UP037
        self._repository = ScheduledTaskRepository(db) if db is not None else None
        # Phase 1：槽位级 occurrence 账本（仅 SQLite 模式）。JSON/单测模式为
        # None，行为退化为 Phase 0（任务级认领）。构造后顺手清理 30 天前记录。
        self._occurrence_repository = (
            ScheduledOccurrenceRepository(db) if db is not None else None
        )
        if self._occurrence_repository is not None:
            # S10：构造后按保留策略清理一次（周期维护由 start() 注册的
            # scheduled-occurrence-prune 作业承担）。
            self._prune_occurrences()
        # 注入的任务执行器（由 main.py lifespan 装配后调用 ``set_executor``
        # 填入）。为 ``None`` 时 ``_fire`` 降级到 ``deliver`` 行为，保证启动
        # 顺序不影响基础功能。
        self._executor: Optional[TaskRunner] = None
        # S1：leader 侧配置同步线程（感知 follower 的增删改）。
        self._sync_thread: Optional[threading.Thread] = None
        self._sync_stop = threading.Event()
        self._startup_catch_up_seq = 0
        if self._repository is None:
            self._load_from_disk()
        else:
            self._migrate_from_json()
            self._load_from_repo()
        self._reschedule_all()

    def set_executor(self, runner: Optional[TaskRunner]) -> None:
        """注入任务执行器（由 ``main.py`` 装配期调用）。

        ``runner`` 必须是同步可调用对象，由调度线程直接调用；内部负责把
        异步的 ``ChatService.run_turn_tracked`` 桥接到主事件循环并返回
        ``RunOutcome``。传 ``None`` 清除注入（仅测试使用）。
        """
        self._executor = runner

    # ---------- public API ----------

    def list_tasks(self) -> List[ScheduledTask]:
        with self._lock:
            return list(self._tasks.values())

    def get_task(self, task_id: str) -> ScheduledTask:
        with self._lock:
            if task_id not in self._tasks:
                raise TaskNotFoundError(task_id)
            return self._tasks[task_id]

    def _validate_schedule(self, task_type: str, schedule: Dict[str, Any], require_future: bool = True) -> Dict[str, Any]:
        # Legacy service callers omit kind; normalize it from task_type while
        # still rejecting an explicit mismatch. REST ScheduleIn requires kind.
        if task_type not in ("once", "recurring") or schedule.get("kind", task_type) != task_type:
            raise ValidationError("type must match schedule.kind")
        if task_type == "once":
            try:
                at_ms = int(schedule["at"])
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ValidationError("one-shot 'at' must be a timestamp") from exc
            if require_future and at_ms <= int(time.time() * 1000):
                raise ValidationError("one-shot 'at' must be in the future")
            # 2026-09-19: 上界校验。此前只查下限，超出 datetime 可表示范围
            # 的 at（如 1e17 ms）会先被持久化、再在 _schedule_job 抛
            # ValueError —— 任务留在磁盘上但调度失败，且重启时
            # _reschedule_all 抛同一异常导致 SchedulerService 构造失败
            # （后端起不来）。必须在落盘前拦下。
            try:
                _epoch_ms_to_dt(at_ms)
            except (ValueError, OverflowError, OSError) as exc:
                raise ValidationError("one-shot 'at' is out of the representable date range") from exc
            return {"kind": "once", "at": at_ms}
        cron_expr = str(schedule.get("cron") or "").strip()
        try:
            CronTrigger.from_crontab(cron_expr)
        except (ValueError, TypeError) as exc:
            raise ValidationError("invalid five-field cron expression") from exc
        if not croniter.is_valid(cron_expr):
            raise ValidationError("invalid cron expression")
        return {"kind": "recurring", "cron": cron_expr}

    @staticmethod
    def _validate_misfire_fields(
        grace_ms: Optional[int], on_miss: Optional[str]
    ) -> None:
        if (
            grace_ms is not None
            and (
                isinstance(grace_ms, bool)
                or not isinstance(grace_ms, int)
                or grace_ms < 0
            )
        ):
            raise ValidationError(
                "misfire_grace_ms must be a non-negative integer"
            )
        if on_miss is not None and on_miss not in ("skip", "run_late", "expire"):
            raise ValidationError(
                "misfire_on_miss must be one of skip/run_late/expire"
            )

    @staticmethod
    def _validate_timezone_name(timezone: Optional[str]) -> Optional[str]:
        """校验 per-task 时区（S9）；``None`` 表示沿用服务本地时区。

        返回规范化（strip 后）的值；非法名抛 ``ValidationError``（API 层转 422）。
        """
        if timezone is None:
            return None
        if not isinstance(timezone, str) or not is_valid_timezone(timezone.strip()):
            raise ValidationError(
                "timezone must be 'local', 'UTC', or a valid IANA name"
            )
        return timezone.strip()

    def _next_run_for(
        self,
        schedule: Dict[str, Any],
        enabled: bool,
        task_id: Optional[str] = None,
        timezone_name: Optional[str] = None,
    ) -> Optional[int]:
        if not enabled:
            return None
        try:
            if schedule.get("kind") == "once":
                return schedule["at"]
            return self._compute_next_cron_run(
                schedule["cron"], task_id=task_id, timezone_name=timezone_name
            )
        except (ValueError, KeyError, TypeError):
            # 2026-09-19: 磁盘脏数据（损坏 cron / 缺字段）不得阻断启动。
            # _record_run 会经此计算 next_run；若在此抛异常，_reschedule_all
            # 的逐条容错会被击穿 —— croniter 的 CroniterBadCronError 继承
            # ValueError，会一路穿透 __init__ 使后端起不来。
            logger.warning("cannot compute next run for %r", schedule, exc_info=True)
            return None

    def add_task(
        self,
        name: str,
        task_type: Literal["once", "recurring"],
        schedule: Dict[str, Any],
        session_id: str,
        content: str,
        enabled: bool = True,
        max_runs: Optional[int] = None,
        mode: Literal["execute", "deliver"] = "execute",
        misfire_grace_ms: Optional[int] = None,
        misfire_on_miss: Optional[Literal["skip", "run_late", "expire"]] = None,
        timezone: Optional[str] = None,
    ) -> ScheduledTask:
        if not name or not name.strip():
            raise ValidationError("name must not be empty")
        if not content or not content.strip():
            raise ValidationError("content must not be empty")
        if not isinstance(enabled, bool):
            raise ValidationError("enabled must be bool")
        if max_runs is not None and (isinstance(max_runs, bool) or not isinstance(max_runs, int) or max_runs < 1):
            raise ValidationError("max_runs must be a positive integer")
        if mode not in ("execute", "deliver"):
            raise ValidationError("mode must be 'execute' or 'deliver'")
        self._validate_misfire_fields(misfire_grace_ms, misfire_on_miss)
        timezone = self._validate_timezone_name(timezone)
        if not self._session_repo_exists(session_id):
            raise ValidationError(f"session not found: {session_id}")
        validated_schedule = self._validate_schedule(task_type, schedule)
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        task = ScheduledTask(
            id=task_id, name=name.strip(), type=task_type,
            schedule=validated_schedule, session_id=session_id, content=content,
            enabled=enabled, created_at=int(time.time() * 1000),
            next_run=self._next_run_for(
                validated_schedule,
                enabled,
                task_id=task_id,
                timezone_name=timezone,
            ),
            max_runs=max_runs, mode=mode,
            misfire_grace_ms=misfire_grace_ms,
            misfire_on_miss=misfire_on_miss,
            timezone=timezone,
        )
        with self._lock:
            self._tasks[task.id] = task
            self._persist(task)
            self._schedule_job(task)
        logger.info("scheduled task added: %s (%s, mode=%s)", task.id, task.type, task.mode)
        return task

    def update_task(self, task_id: str, **changes: Any) -> ScheduledTask:
        with self._lock:
            if task_id not in self._tasks:
                raise TaskNotFoundError(task_id)
            if task_id in self._running:
                raise ValidationError("task is running; retry editing after it finishes")
            if self._repository is not None:
                try:
                    if self._repository.is_claimed(task_id):
                        raise ValidationError(
                            "task is running on another instance; retry editing "
                            "after it finishes"
                        )
                except ValidationError:
                    raise
                except Exception:  # noqa: BLE001 — 认领检查失败不阻断编辑
                    logger.debug("cross-instance claim check failed", exc_info=True)
            current = self._tasks[task_id]
            # 多实例：以 DB 最新行作为运行态基线，避免 follower 的陈旧副本
            # 覆盖 leader 已写入的 last_run/next_run/claim 等字段。
            if self._repository is not None:
                try:
                    latest = self._repository.get(task_id)
                    if latest is not None:
                        current = ScheduledTask.from_dict(latest)
                except Exception:  # noqa: BLE001
                    logger.debug("task update baseline read failed", exc_info=True)
            allowed = {
                "name", "enabled", "type", "schedule", "content", "session_id",
                "max_runs", "mode", "misfire_grace_ms", "misfire_on_miss",
                "timezone",
            }
            if set(changes) - allowed:
                raise ValidationError("unknown task field")
            new_name = changes.get("name", current.name)
            new_enabled = changes.get("enabled", current.enabled)
            new_content = changes.get("content", current.content)
            new_session = changes.get("session_id", current.session_id)
            new_type = changes.get("type", current.type)
            schedule = changes.get("schedule", current.schedule)
            new_max_runs = changes.get("max_runs", current.max_runs)
            new_mode = changes.get("mode", current.mode)
            new_misfire_grace = changes.get(
                "misfire_grace_ms", current.misfire_grace_ms
            )
            new_misfire_on_miss = changes.get(
                "misfire_on_miss", current.misfire_on_miss
            )
            new_timezone = changes.get("timezone", current.timezone)
            if not isinstance(new_name, str) or not new_name.strip():
                raise ValidationError("name must not be empty")
            if not isinstance(new_content, str) or not new_content.strip():
                raise ValidationError("content must not be empty")
            if not isinstance(new_enabled, bool):
                raise ValidationError("enabled must be bool")
            if new_max_runs is not None and (isinstance(new_max_runs, bool) or not isinstance(new_max_runs, int) or new_max_runs < 1):
                raise ValidationError("max_runs must be a positive integer")
            if new_mode not in ("execute", "deliver"):
                raise ValidationError("mode must be 'execute' or 'deliver'")
            self._validate_misfire_fields(
                new_misfire_grace, new_misfire_on_miss
            )
            new_timezone = self._validate_timezone_name(new_timezone)
            if new_session != current.session_id and not self._session_repo_exists(new_session):
                raise ValidationError(f"session not found: {new_session}")
            if not isinstance(schedule, dict):
                raise ValidationError("schedule must be an object")
            schedule_changed = new_type != current.type or schedule != current.schedule
            validated = self._validate_schedule(
                new_type, schedule,
                require_future=schedule_changed or (new_enabled and not current.enabled),
            )
            updated = replace(
                current, name=new_name.strip(), enabled=new_enabled, type=new_type,
                schedule=validated, content=new_content, session_id=new_session,
                next_run=self._next_run_for(
                    validated,
                    new_enabled,
                    task_id=task_id,
                    timezone_name=new_timezone,
                ),
                max_runs=new_max_runs, mode=new_mode,
                misfire_grace_ms=new_misfire_grace,
                misfire_on_miss=new_misfire_on_miss,
                timezone=new_timezone,
            )
            self._tasks[task_id] = updated
            self._persist(updated)
            self._reschedule_one(updated)
        logger.info("scheduled task updated: %s", task_id)
        return updated

    def delete_task(self, task_id: str, expected_session_id: Optional[str] = None) -> None:
        """删除任务。``expected_session_id`` 非空时在同一把锁内校验归属，
        不匹配则抛 ``ValidationError`` —— 供 LLM 工具原子地"只删本会话任务"，
        避免先 get_task 校验、再 delete_task 之间的 TOCTOU 窗口（前端 UI 可
        在该窗口把任务迁移到别的会话）。"""
        with self._lock:
            if task_id not in self._tasks:
                raise TaskNotFoundError(task_id)
            if expected_session_id is not None and self._tasks[task_id].session_id != expected_session_id:
                raise ValidationError("task does not belong to the expected session")
            del self._tasks[task_id]
            try:
                self._scheduler.remove_job(task_id)
            except Exception:  # noqa: BLE001 — APScheduler raises if job absent
                logger.debug("apscheduler job %s already absent", task_id)
            self._persist_delete(task_id)
        logger.info("scheduled task deleted: %s", task_id)

    def run_now(self, task_id: str) -> None:
        with self._lock:
            if task_id not in self._tasks:
                raise TaskNotFoundError(task_id)
            task = self._tasks[task_id]
        # S5：手动触发使用独立台账语义 —— 不推进 next_run、不消耗
        # run_count、不改变 enabled（见 _record_run(manual=True)）。
        self._fire(task, manual=True)

    # ---------- evolution tasks (PR-C §5.1) ----------

    def register_evolution_task(
        self,
        name: str,
        task: "BaseEvolutionTask",  # noqa: UP037
        cron_expr: Optional[str] = None,
        *,
        hour: Optional[int] = None,
        minute: Optional[int] = None,
        day_of_week: Optional[str] = None,
    ) -> None:
        """注册一个 evolution 任务到 BackgroundScheduler (不写 JSON 持久化)。

        cron_expr (5-field, e.g. "0 3 * * *") 与 hour+minute+(day_of_week)
        二选一;同时传 → ValueError。job_id 固定 "evolution/<name>",
        replace_existing=True 允许测试重跑。
        """
        if cron_expr and (hour is not None or minute is not None):
            raise ValueError(
                "register_evolution_task: cron_expr 与 hour/minute 互斥"
            )
        if not cron_expr and (hour is None or minute is None):
            raise ValueError(
                "register_evolution_task: 必须传 cron_expr 或 hour+minute"
            )
        if cron_expr:
            expr = cron_expr
        else:
            dow = day_of_week if day_of_week is not None else "*"
            expr = f"{minute} {hour} * * {dow}"
        trigger = CronTrigger.from_crontab(expr)
        self._scheduler.add_job(
            lambda: self._fire_evolution(name, task),
            trigger=trigger,
            id=f"evolution/{name}",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
        )
        self._evolution_tasks[name] = task
        logger.info("Evolution task registered: %s (%s)", name, expr)

    def register_system_task(self, name: str, fn, cron_expr: str) -> None:
        """注册一个系统维护任务（R19-B: SQLite 自动备份等）。

        与 register_evolution_task 的区别：回调是任意可调用对象而非
        BaseEvolutionTask，job_id 前缀 ``system/``。同样不写 JSON 持久化，
        replace_existing 允许重启后重注册。
        """
        trigger = CronTrigger.from_crontab(cron_expr)
        self._scheduler.add_job(
            fn,
            trigger=trigger,
            id=f"system/{name}",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=600,
        )
        logger.info("System task registered: %s (%s)", name, cron_expr)

    def trigger_evolution_task(self, name: str) -> bool:
        """同步触发一个 evolution 任务(运维/手动用)。"""
        task = self._evolution_tasks.get(name)
        if task is None:
            return False
        self._fire_evolution(name, task)
        return True

    def run_evolution_task_now(self, name: str) -> Optional[Dict[str, Any]]:
        """同步运行一个 evolution 任务并返回其统计结果(补跑/运维用)。

        与 trigger_evolution_task 的区别:任务返回值(如 MemoryConsolidationTask
        的 {promoted, decayed, total})透传给调用方,而不是只进日志。
        未注册返回 None;任务内部异常记日志后返回 None(与 _fire_evolution 语义一致)。
        同任务已有运行在跑时返回 None（互斥，避免并发实例）。
        """
        task = self._evolution_tasks.get(name)
        if task is None:
            return None
        return _run_evolution_task(name, task, trigger="catch_up")

    def launch_evolution_task(
        self, name: str, trigger: str = "manual"
    ) -> Optional[Dict[str, Any]]:
        """异步启动一个 evolution 任务（手动触发 API 用）。

        立即返回 ``{"run": snapshot, "started": bool}``：任务已在运行时不
        重复启动，``started=False`` 且 ``run`` 为当前运行快照（幂等 attach）。
        未注册返回 None。
        """
        task = self._evolution_tasks.get(name)
        if task is None:
            return None
        from backend.scheduler.evolution_run_registry import (  # noqa: PLC0415 — 避免包级导入拖慢启动
            get_evolution_run_registry,
        )

        registry = get_evolution_run_registry()
        run_id = registry.begin(name, trigger)
        if run_id is None:
            return {"run": registry.snapshot(name), "started": False}
        threading.Thread(
            target=_run_evolution_task,
            args=(name, task, trigger, run_id),
            name=f"evolution-run-{name}",
            daemon=True,
        ).start()
        return {"run": registry.snapshot(name), "started": True}

    def get_evolution_runs(self) -> Dict[str, Dict[str, Any]]:
        """各已注册进化任务的最近运行快照（running / 终态）。"""
        from backend.scheduler.evolution_run_registry import (  # noqa: PLC0415
            get_evolution_run_registry,
        )

        registry = get_evolution_run_registry()
        runs: Dict[str, Dict[str, Any]] = {}
        for name in self._evolution_tasks:
            snapshot = registry.snapshot(name)
            if snapshot is not None:
                runs[name] = snapshot
        return runs

    def get_evolution_task_names(self) -> List[str]:
        """已注册的 evolution 任务名列表。"""
        return list(self._evolution_tasks.keys())

    def cancel_evolution_task(self, name: str) -> Optional[Dict[str, Any]]:
        """请求取消正在运行的进化任务；未注册返回 None（协作式，幂等）。"""
        if name not in self._evolution_tasks:
            return None
        from backend.scheduler.evolution_run_registry import (  # noqa: PLC0415
            get_evolution_run_registry,
        )

        registry = get_evolution_run_registry()
        registry.request_cancel(name)
        return registry.snapshot(name)

    def _fire_evolution(self, name: str, task: "BaseEvolutionTask") -> None:  # noqa: UP037
        """APScheduler 触发的实际执行函数。"""
        _run_evolution_task(name, task, trigger="scheduled")

    def start(self) -> None:
        if self._scheduler_shutdown:
            # 失主后重新接管：重建 BackgroundScheduler 并重新登记全部作业。
            self._scheduler = BackgroundScheduler(
                daemon=True, timezone=local_timezone()
            )
            self._scheduler_shutdown = False
            self._reschedule_all()
        if not self._scheduler.running:
            # S2/S3：启动期折叠停机期间的漏槽（latest-only），并给 run_late
            # 补跑留出有界间隔，避免"重启即风暴"。仅 leader 调用本方法。
            self._fold_missed_on_startup_all()
            self._scheduler.start()
            logger.info("scheduler started with %d jobs", len(self._tasks))
        else:
            # 失主时通过 pause() 降级；重新接管时恢复处理（幂等）。
            self._scheduler.resume()
        self._ensure_occurrence_prune_job()
        self._start_sync_thread()

    def pause(self) -> None:
        """降级：暂停 APScheduler 的处理与配置同步，但保留作业登记。

        与 ``shutdown`` 不同，pause 后可由 ``start()`` 直接恢复，不会丢失
        evolution/system 等不在持久化任务表中的作业。
        """
        self._stop_sync_thread()
        if self._scheduler.running:
            self._scheduler.pause()
        logger.info("scheduler paused (leadership lost)")

    def shutdown(self) -> None:
        self._stop_sync_thread()
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)
            self._scheduler_shutdown = True
        logger.info("scheduler shut down")

    def is_running(self) -> bool:
        return self._scheduler.running

    # ---------- TEC M4.1 — shared job registration ----------
    # These let sub-schedulers (e.g. todo_reminder) register jobs on the
    # single shared BackgroundScheduler instead of spawning their own,
    # consolidating all periodic/one-shot scheduling into one process thread.

    def add_interval_job(
        self,
        fn: Any,
        minutes: int,
        job_id: str,
        **kwargs: Any,
    ) -> None:
        """Register an interval-based job on the shared BackgroundScheduler."""
        self._scheduler.add_job(
            fn,
            IntervalTrigger(minutes=minutes),
            id=job_id,
            replace_existing=True,
            **kwargs,
        )

    def add_oneshot_job(
        self,
        fn: Any,
        run_date: datetime,
        job_id: str,
        **kwargs: Any,
    ) -> None:
        """Register a one-shot DateTrigger job on the shared BackgroundScheduler."""
        self._scheduler.add_job(
            fn,
            DateTrigger(run_date=run_date),
            id=job_id,
            replace_existing=True,
            **kwargs,
        )

    def remove_shared_job(self, job_id: str) -> None:
        """Remove a job by id from the shared BackgroundScheduler (no-op if absent)."""
        import contextlib

        with contextlib.suppress(JobLookupError):
            self._scheduler.remove_job(job_id)

    # ---------- S10：occurrence 账本保留策略 ----------

    def _ensure_occurrence_prune_job(self) -> None:
        """leader 侧注册账本周期维护作业（幂等；pause/resume 不丢）。

        interval 由保留策略配置（默认每日一次），首个 tick 在
        ``now + interval``，构造期的即时清理已由 ``_prune_occurrences`` 完成。
        """
        if self._occurrence_repository is None:
            return
        try:
            self.add_interval_job(
                self._prune_occurrences,
                self._retention_policy.prune_interval_minutes,
                job_id=PRUNE_JOB_ID,
                max_instances=1,
                coalesce=True,
            )
        except Exception:  # noqa: BLE001 — 注册失败不得阻断启动
            logger.exception("occurrence prune job registration failed")

    def _prune_occurrences(self) -> None:
        """按保留策略清理 occurrence 账本：时间窗口 + 终态行数上限。"""
        if self._occurrence_repository is None:
            return
        from datetime import timedelta

        policy = self._retention_policy
        cutoff = (utc_now() - timedelta(days=policy.retention_days)).isoformat()
        try:
            removed_by_age = self._occurrence_repository.prune(
                cutoff, limit=policy.max_terminal_rows
            )
            removed_by_count = self._occurrence_repository.prune_over_limit(
                policy.max_terminal_rows
            )
        except Exception:  # noqa: BLE001 — 清理失败留待下个周期
            logger.exception("occurrence retention prune failed (ignored)")
            return
        if removed_by_age or removed_by_count:
            logger.info(
                "occurrence prune removed %d by age, %d over row limit",
                removed_by_age,
                removed_by_count,
            )

    # ---------- internal helpers ----------

    # ── S1：多实例任务定义同步 ─────────────────────────────────────
    @staticmethod
    def _task_definition(task: ScheduledTask) -> tuple:
        """只比较「定义」字段；运行态字段（last_run/next_run/claim）不参与，
        避免 leader 自己的执行写回被误判为定义变更。"""
        return (
            task.name,
            task.type,
            json.dumps(task.schedule, sort_keys=True, ensure_ascii=False),
            task.session_id,
            task.content,
            task.enabled,
            task.max_runs,
            task.mode,
            task.misfire_grace_ms,
            task.misfire_on_miss,
            task.timezone,
        )

    def _start_sync_thread(self) -> None:
        if self._repository is None:
            return
        if self._sync_thread is not None and self._sync_thread.is_alive():
            return
        self._sync_stop.clear()
        self._sync_thread = threading.Thread(
            target=self._sync_loop,
            name="scheduler-task-sync",
            daemon=True,
        )
        self._sync_thread.start()

    def _stop_sync_thread(self) -> None:
        self._sync_stop.set()
        thread = self._sync_thread
        self._sync_thread = None
        if (
            thread is not None
            and thread.is_alive()
            and thread is not threading.current_thread()
        ):
            thread.join(timeout=2.0)

    def _sync_loop(self) -> None:
        while not self._sync_stop.wait(TASK_SYNC_INTERVAL_SECONDS):
            try:
                self._sync_from_repository()
            except Exception:  # noqa: BLE001 — 同步失败不得拖垮调度线程
                logger.exception("scheduled task definition sync failed (ignored)")

    def _sync_from_repository(self) -> int:
        """从 SQLite 重读任务定义，应用 follower 的增/删/改。

        只感知定义字段变化；leader 的运行态字段保持不变。删除在 DB 中生效
        后，leader 下一个同步周期移除内存任务与 APScheduler 作业。
        返回变更条数。
        """
        if self._repository is None:
            return 0
        try:
            rows = self._repository.list_all()
        except Exception:  # noqa: BLE001
            logger.debug("task sync read failed", exc_info=True)
            return 0
        db_tasks: Dict[str, ScheduledTask] = {}
        for row in rows:
            try:
                task = ScheduledTask.from_dict(row)
            except Exception:  # noqa: BLE001 — 单条坏数据跳过
                logger.warning("task sync: skipping malformed row %r", row.get("id"))
                continue
            db_tasks[task.id] = task

        changed = 0
        with self._lock:
            for task_id in set(self._tasks) - set(db_tasks):
                self._tasks.pop(task_id, None)
                with suppress(JobLookupError):
                    self._scheduler.remove_job(task_id)
                changed += 1
            for task_id, incoming in db_tasks.items():
                current = self._tasks.get(task_id)
                if current is None:
                    self._tasks[task_id] = incoming
                    self._schedule_job(incoming)
                    changed += 1
                    continue
                if self._task_definition(current) == self._task_definition(incoming):
                    continue
                merged = replace(
                    current,
                    name=incoming.name,
                    type=incoming.type,
                    schedule=incoming.schedule,
                    session_id=incoming.session_id,
                    content=incoming.content,
                    enabled=incoming.enabled,
                    max_runs=incoming.max_runs,
                    mode=incoming.mode,
                    misfire_grace_ms=incoming.misfire_grace_ms,
                    misfire_on_miss=incoming.misfire_on_miss,
                    timezone=incoming.timezone,
                    next_run=self._next_run_for(
                        incoming.schedule,
                        incoming.enabled,
                        task_id=task_id,
                        timezone_name=incoming.timezone,
                    ),
                    pending_occurrence_run_id=None,
                    pending_occurrence_scheduled_at=None,
                )
                self._tasks[task_id] = merged
                self._persist(merged)
                self._schedule_job(merged)
                changed += 1
        if changed:
            logger.info(
                "scheduled task definitions synced from DB: %d change(s)", changed
            )
        return changed

    # ── S2/S3：misfire 覆盖、漏槽折叠、稳定抖动 ─────────────────────
    def _policy_for(self, task: ScheduledTask) -> MisfirePolicy:
        grace = (
            task.misfire_grace_ms
            if task.misfire_grace_ms is not None
            else self._misfire_policy.grace_ms
        )
        action = task.misfire_on_miss or self._misfire_policy.on_miss
        if action not in ("skip", "run_late", "expire"):
            action = self._misfire_policy.on_miss
        return MisfirePolicy(grace_ms=int(grace), on_miss=action)

    @staticmethod
    def _is_staggered_cron(cron_expr: str) -> bool:
        """整点任务（minute=0 且 hour=*）需要稳定抖动打散洪峰。"""
        fields = cron_expr.split()
        return len(fields) == 5 and fields[0] == "0" and fields[1] == "*"

    @staticmethod
    def _stagger_offset_ms(task_id: str) -> int:
        digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
        return int(digest[:8], 16) % STAGGER_WINDOW_MS

    def _fold_missed_on_startup_all(self) -> None:
        if self._repository is None:
            return
        self._startup_catch_up_seq = 0
        for task in list(self._tasks.values()):
            try:
                self._fold_missed_for_task(task)
            except Exception:  # noqa: BLE001 — 单条失败不阻断启动
                logger.exception(
                    "task %s: missed-slot folding failed (ignored)", task.id
                )

    def _fold_missed_for_task(self, task: ScheduledTask) -> None:
        """停机期间错过的 recurring 槽位只折叠为一次审计：

        - ``skip``：不回放，推进到下一个未来 cron 点；
        - ``run_late``：只补跑最新一次，其余折叠（按启动序号错峰，避免风暴）；
        - ``expire``：禁用任务。
        """
        if task.type != "recurring" or not task.enabled or task.next_run is None:
            return
        now_ms = int(time.time() * 1000)
        policy = self._policy_for(task)
        if now_ms - task.next_run <= policy.grace_ms:
            return
        cron_expr = str(task.schedule.get("cron") or "")
        count = 0
        try:
            tz = (
                resolve_timezone(task.timezone)
                if task.timezone
                else local_timezone()
            )
            itr = croniter(
                cron_expr, _epoch_ms_to_dt(task.next_run - 1000).astimezone(tz)
            )
            while count < MISFIRE_FOLD_LIMIT:
                candidate = int(itr.get_next(datetime).timestamp() * 1000)
                if candidate > now_ms:
                    break
                count += 1
        except Exception:  # noqa: BLE001 — cron 脏数据交给 _schedule_job 处理
            logger.warning("task %s: cannot fold missed slots", task.id, exc_info=True)
            return
        if count == 0:
            count = 1
        first_ms = task.next_run
        self._record_terminal_occurrence(
            task,
            make_run_id(task.id, first_ms),
            first_ms,
            STATUS_SKIPPED,
            f"misfire: {count} missed slot(s) folded (latest-only catch-up)",
        )

        action = policy.on_miss
        updated: Optional[ScheduledTask] = None
        with self._lock:
            current = self._tasks.get(task.id)
            if current is None or current.next_run != task.next_run:
                return
            if action == "expire":
                updated = replace(
                    current,
                    enabled=False,
                    next_run=None,
                    last_attempt=now_ms,
                    last_status="expired",
                    last_error=(
                        f"misfire: {count} missed slot(s) exceeded grace "
                        "(expired on startup)"
                    ),
                    pending_occurrence_run_id=None,
                    pending_occurrence_scheduled_at=None,
                )
            elif action == "run_late":
                delay_ms = (
                    self._startup_catch_up_seq * STARTUP_CATCH_UP_SPACING_MS
                )
                self._startup_catch_up_seq += 1
                updated = replace(
                    current,
                    next_run=now_ms + delay_ms,
                    last_attempt=now_ms,
                    last_status="missed",
                    last_error=(
                        f"misfire: {count} missed slot(s); running latest once "
                        f"in {delay_ms}ms"
                    ),
                    pending_occurrence_run_id=None,
                    pending_occurrence_scheduled_at=None,
                )
            else:  # skip
                updated = replace(
                    current,
                    next_run=self._next_run_for(
                        current.schedule,
                        current.enabled,
                        task_id=current.id,
                        timezone_name=current.timezone,
                    ),
                    last_attempt=now_ms,
                    last_status="missed",
                    last_error=f"misfire: {count} missed slot(s) skipped",
                    pending_occurrence_run_id=None,
                    pending_occurrence_scheduled_at=None,
                )
            self._tasks[task.id] = updated
            self._persist(updated)
            if updated.enabled:
                self._schedule_job(updated)
            else:
                with suppress(JobLookupError):
                    self._scheduler.remove_job(updated.id)
        logger.info(
            "task %s: folded %d missed slot(s) on startup (action=%s)",
            task.id,
            count,
            action,
        )

    def _record_oneshot_missed(self, task: ScheduledTask) -> None:
        """启动期错过的一次性任务：落 ``missed`` 而非 ``failed`` 并写槽位账本。"""
        now_ms = int(time.time() * 1000)
        at_ms = int(task.schedule.get("at", now_ms))
        self._record_terminal_occurrence(
            task,
            make_run_id(task.id, at_ms),
            at_ms,
            STATUS_MISSED,
            "missed: backend was down at fire time",
        )
        updated: Optional[ScheduledTask] = None
        with self._lock:
            current = self._tasks.get(task.id)
            if current is None:
                return
            updated = replace(
                current,
                enabled=False,
                last_attempt=now_ms,
                last_status="missed",
                last_error="missed: backend was down at fire time",
                next_run=None,
                pending_occurrence_run_id=None,
                pending_occurrence_scheduled_at=None,
            )
            self._tasks[task.id] = updated
            self._persist(updated)
        logger.warning(
            "task %s: one-shot fire time (%s) missed during downtime; recorded as missed",
            task.id,
            task.schedule.get("at"),
        )

    # ── S4：执行期间续约 SQL 认领租约 ───────────────────────────────
    def _start_claim_heartbeat(self, task_id: str) -> Optional[threading.Event]:
        if self._repository is None:
            return None
        stop = threading.Event()

        def _beat() -> None:
            while not stop.wait(CLAIM_HEARTBEAT_INTERVAL_SECONDS):
                try:
                    self._repository.heartbeat_lease(
                        task_id,
                        lease_seconds=SCHEDULED_TASK_CLAIM_LEASE_SECONDS,
                    )
                except Exception:  # noqa: BLE001 — 续约失败留给恢复扫描兜底
                    logger.debug(
                        "task %s: claim lease heartbeat failed", task_id,
                        exc_info=True,
                    )

        threading.Thread(
            target=_beat,
            name=f"scheduled-lease-{task_id}",
            daemon=True,
        ).start()
        return stop

    def _session_repo_exists(self, session_id: str) -> bool:
        exists = getattr(self._session_repo, "exists", None)
        if callable(exists):
            return bool(exists(session_id))
        get = getattr(self._session_repo, "get", None)
        if callable(get):
            return get(session_id) is not None
        return True  # no repo available — allow (used in unit tests with full mock)

    def _compute_next_cron_run(
        self,
        cron_expr: str,
        task_id: Optional[str] = None,
        timezone_name: Optional[str] = None,
    ) -> int:
        # S9：按任务自己的墙钟语义计算（DST fall-back 取更早候选、
        # spring-forward 缺失时刻跳过，见 backend.services.cron_time）。
        tz = resolve_timezone(timezone_name) if timezone_name else local_timezone()
        base_ms = next_cron_ms(cron_expr, tz)
        # S3：整点任务按 task_id 生成稳定 offset（默认 0–5 分钟窗口），
        # 重启后 offset 不变，既打散整点洪峰又避免调度漂移。
        if task_id and self._is_staggered_cron(cron_expr):
            base_ms += self._stagger_offset_ms(task_id)
        return base_ms

    def _reschedule_all(self) -> None:
        # 2026-09-19: 单条坏任务不得阻断启动。磁盘上可能留有旧版本写入的
        # 不可调度条目（如超出 datetime 范围的 once 'at'）；此前
        # _schedule_job 抛出的异常会一路穿透 __init__，使 SchedulerService
        # 构造失败 → 后端起不来，且用户无从下手（须手删 JSON）。现在逐条
        # 容错：失败的那条标记为 missed 使 UI 可见，其余正常登记。
        for task in list(self._tasks.values()):
            try:
                self._schedule_job(task)
            except Exception:  # noqa: BLE001 — 隔离单条脏数据
                logger.exception("task %s: scheduling failed, marking missed", task.id)
                self._record_run(task, error="invalid: task could not be scheduled")

    def _reschedule_one(self, task: ScheduledTask) -> None:
        with suppress(JobLookupError):
            self._scheduler.remove_job(task.id)
        self._schedule_job(task)

    def _schedule_job(self, task: ScheduledTask) -> None:
        if not task.enabled:
            return
        now_ms = int(time.time() * 1000)
        if task.type == "once":
            run_dt = _epoch_ms_to_dt(task.schedule["at"])
            # 2026-09 修复: 后端停机跨过触发点的一次性任务 —— APScheduler
            # misfire 会静默跳过, 任务停留 enabled 且 next_run 是过去值,
            # 提醒永久丢失且 UI 无法察觉。重启登记时已过期的直接记为
            # missed, 用户在任务列表能看到失败原因并可手动重跑。
            if run_dt.timestamp() * 1000 <= time.time() * 1000:
                logger.warning(
                    "task %s: one-shot 触发点 (%s) 已在停机期间错过, 标记 missed",
                    task.id,
                    run_dt.isoformat(),
                )
                # 2026-09-19 安全审查修复: 去掉外层 `with self._lock:` —
                # _record_run 内部自行获锁（scheduler.py:480），threading.Lock
                # 不可重入，嵌套获锁会死锁。触发场景：后端重启时磁盘上有
                # 已过期的一次性任务，_schedule_job 在 __init__ 的
                # _reschedule_all 中被调用，导致后端永久挂起。
                self._record_oneshot_missed(task)
                return
            trigger = DateTrigger(run_date=run_dt)
        elif (
            task.next_run is not None
            and task.next_run > now_ms - 1_000
            and (
                task.last_status in ("failed", "missed")
                or self._is_staggered_cron(str(task.schedule.get("cron") or ""))
            )
        ):
            # TEC Phase 0 fix：失败退避跨重启保留。last_status=failed 且
            # next_run 在未来，说明这是上次失败写入的退避重试时间；用
            # DateTrigger 按该时刻登记，而不是让 CronTrigger 立刻接回正常
            # 节奏（否则退避形同虚设）。
            # S3：整点任务同样按 next_run（含稳定 offset）登记一次性触发，
            # 使抖动真正生效且重启后不漂移。last_status=missed 覆盖
            # run_late 启动补跑（next_run 可能等于 now）。
            trigger = DateTrigger(
                run_date=_epoch_ms_to_dt(max(task.next_run, now_ms))
            )
        else:
            tz = (
                resolve_timezone(task.timezone)
                if task.timezone
                else local_timezone()
            )
            trigger = CronTrigger.from_crontab(task.schedule["cron"], timezone=tz)
        # APScheduler 在调度器未启动（以及部分运行态路径）下不会用
        # replace_existing 覆盖已存在的同 id 作业，必须显式移除后再登记，
        # 否则"退避 DateTrigger → 成功后恢复 CronTrigger"会静默失败。
        with suppress(JobLookupError):
            self._scheduler.remove_job(task.id)
        self._scheduler.add_job(
            self._fire_scheduled,
            trigger=trigger,
            args=[task],
            id=task.id,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            # 让 MisfirePolicy 成为唯一的迟到判定者（APScheduler 默认 1s
            # 宽限会静默丢弃迟到槽位）。
            misfire_grace_time=None,
        )

    def _schedule_retry(self, task: ScheduledTask, run_ms: int) -> None:
        """把失败任务的 APScheduler 作业重排为指定时刻的一次性重试。

        此前失败分支只写 ``next_run`` 字段，作业仍是原 CronTrigger：退避
        时间形同虚设，且 MisfirePolicy 用该字段判定迟到会导致下一个正常
        cron 点被误判并再次失败。这里用 DateTrigger 让 APScheduler 与
        ``next_run`` 真正一致。
        """
        if not task.enabled:
            return
        try:
            run_dt = _epoch_ms_to_dt(int(run_ms))
        except (ValueError, OverflowError, OSError):
            logger.warning(
                "task %s: retry time %r out of range, cannot reschedule",
                task.id, run_ms,
            )
            return
        with suppress(JobLookupError):
            self._scheduler.remove_job(task.id)
        self._scheduler.add_job(
            self._fire_scheduled,
            trigger=DateTrigger(run_date=run_dt),
            args=[task],
            id=task.id,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=None,
        )
        logger.info(
            "task %s: retry scheduled at %s", task.id, run_dt.isoformat()
        )

    def _restore_cron_if_retry(self, task: ScheduledTask) -> None:
        """执行成功后若作业仍停在退避 DateTrigger，恢复为正常 CronTrigger。"""
        try:
            job = self._scheduler.get_job(task.id)
        except Exception:  # noqa: BLE001 — 调度器未启动等场景
            job = None
        if job is not None and not isinstance(job.trigger, CronTrigger):
            self._schedule_job(task)

    def _fire_scheduled(self, task: ScheduledTask) -> None:
        """Ignore stale queued callbacks; explicit manual attempts stay separate."""
        with self._lock:
            current = self._tasks.get(task.id)
            if current is None or not current.enabled or current.schedule != task.schedule:
                return
        now_ms = int(time.time() * 1000)
        # Phase 1：确定槽位归属。失败退避重试沿用持久化的 pending 槽位；
        # 普通触发用 next_run（计划发生时刻）作 scheduled_at，使 run_id 稳定。
        if (
            current.pending_occurrence_run_id is not None
            and current.pending_occurrence_scheduled_at is not None
        ):
            occurrence_run_id = current.pending_occurrence_run_id
            scheduled_at = current.pending_occurrence_scheduled_at
        else:
            scheduled_at = (
                current.next_run if current.next_run is not None else now_ms
            )
            occurrence_run_id = make_run_id(current.id, scheduled_at)
        # TEC M4.2：misfire 检查（仅 APScheduler 触发的 scheduled  firing）。
        # run_now() 手动触发不受 misfire 策略约束。
        if current.next_run is not None:
            overdue_ms = now_ms - current.next_run
            policy = self._policy_for(current)
            if overdue_ms > policy.grace_ms:
                if policy.on_miss == "skip":
                    logger.info(
                        "task %s misfire skipped (overdue %dms > grace %dms)",
                        current.id, overdue_ms, policy.grace_ms,
                    )
                    self._record_misfire(current, overdue_ms, "skip")
                    self._record_missed_slot(
                        current,
                        "skip",
                        overdue_ms,
                        occurrence_run_id,
                        scheduled_at,
                    )
                    return
                if policy.on_miss == "expire":
                    logger.warning(
                        "task %s misfire expired (overdue %dms > grace %dms)",
                        current.id, overdue_ms, policy.grace_ms,
                    )
                    self._record_misfire(current, overdue_ms, "expire")
                    self._record_terminal_occurrence(
                        current,
                        occurrence_run_id,
                        scheduled_at,
                        STATUS_MISSED,
                        f"misfire: grace period exceeded (expire, overdue {overdue_ms}ms)",
                    )
                    self._expire_task(current)
                    return
                # "run_late" — 仍然执行，但标记迟到
                logger.warning(
                    "task %s firing late (overdue %dms), proceeding per run_late policy",
                    current.id, overdue_ms,
                )
                # MEDIUM-2 修正：run_late 也是用户诊断 "为什么我的任务晚了" 的关键事件
                self._record_misfire(current, overdue_ms, "run_late")
        try:
            self._fire(
                current,
                occurrence_run_id=occurrence_run_id,
                scheduled_at=scheduled_at,
            )
        except ValidationError:
            logger.info("task %s already running; skip overlapping automatic callback", task.id)

    def _record_misfire(
        self, task: ScheduledTask, overdue_ms: int, action: Literal["skip", "expire", "run_late"]
    ) -> None:
        """记录 misfire 事件到诊断环形缓冲（TEC v2 G7）。"""
        from backend.utils.timezones import utc_now

        try:
            self._misfire_log.append({
                "task_id": task.id,
                "task_name": task.name,
                "at": utc_now().isoformat(),
                "overdue_ms": overdue_ms,
                "action": action,
            })
        except Exception:  # noqa: BLE001 — 诊断记录失败不得阻断任务
            logger.debug("misfire log append failed", exc_info=True)

    def _record_claim_failure(self, task_id: str) -> None:
        """记录 SQL 认领失败到诊断环形缓冲（TEC v2 G7）。"""
        from backend.utils.timezones import utc_now

        try:
            self._claim_failures.append({
                "task_id": task_id,
                "at": utc_now().isoformat(),
            })
        except Exception:  # noqa: BLE001 — 诊断记录失败不得阻断任务
            logger.debug("claim failure log append failed", exc_info=True)

    def _record_terminal_occurrence(
        self,
        task: ScheduledTask,
        run_id: str,
        scheduled_at: int,
        status: str,
        error: Optional[str],
    ) -> None:
        """把未执行/中断的槽位直接落终态（skipped / missed / unknown）。"""
        if self._occurrence_repository is None:
            return
        try:
            self._occurrence_repository.record_terminal(
                task.id,
                scheduled_at,
                run_id,
                status,
                error=error,
            )
        except Exception:  # noqa: BLE001 — 账本故障不得阻断调度
            logger.exception("task %s: occurrence terminal write failed", task.id)

    def _clear_pending_occurrence(self, task_id: str) -> None:
        """槽位已终态：清 pending 并恢复常规 cron 调度。"""
        updated: Optional[ScheduledTask] = None
        with self._lock:
            current = self._tasks.get(task_id)
            if current is None or current.pending_occurrence_run_id is None:
                return
            updated = replace(
                current,
                next_run=self._next_run_for(
                    current.schedule,
                    current.enabled,
                    task_id=task_id,
                    timezone_name=current.timezone,
                ),
                pending_occurrence_run_id=None,
                pending_occurrence_scheduled_at=None,
            )
            self._tasks[task_id] = updated
            self._persist(updated)
        if updated is not None and updated.enabled:
            self._schedule_job(updated)

    def _record_missed_slot(
        self,
        task: ScheduledTask,
        action: str,
        overdue_ms: int,
        run_id: str,
        scheduled_at: int,
    ) -> None:
        """misfire skip：落 ``skipped`` 账并推进到下一个 cron 点。

        与失败不同：错过槽位不计入连续失败、不触发退避重试（hermes
        "错过不补"语义）；用户可在 occurrences 端点回看缺口。
        """
        self._record_terminal_occurrence(
            task,
            run_id,
            scheduled_at,
            STATUS_SKIPPED,
            f"misfire: grace period exceeded ({action}, overdue {overdue_ms}ms)",
        )
        updated: Optional[ScheduledTask] = None
        with self._lock:
            current = self._tasks.get(task.id)
            if current is None:
                return
            now = int(time.time() * 1000)
            keep_enabled = current.enabled and current.type == "recurring"
            updated = replace(
                current,
                enabled=keep_enabled,
                last_attempt=now,
                last_status="missed",
                last_error=f"misfire: grace period exceeded ({action})",
                next_run=self._next_run_for(
                    current.schedule,
                    keep_enabled,
                    task_id=current.id,
                    timezone_name=current.timezone,
                ),
                pending_occurrence_run_id=None,
                pending_occurrence_scheduled_at=None,
            )
            self._tasks[task.id] = updated
            self._persist(updated)
        self._consecutive_failures.pop(task.id, None)
        if updated is not None and updated.enabled:
            self._schedule_job(updated)
        logger.info(
            "task %s: missed slot recorded and advanced (action=%s)",
            task.id, action,
        )

    def _expire_task(self, task: ScheduledTask) -> None:
        """禁用任务并标记为 expired（misfire "expire" 策略）。"""
        with self._lock:
            if task.id not in self._tasks:
                return
            current = self._tasks[task.id]
            now = int(time.time() * 1000)
            self._tasks[task.id] = replace(
                current,
                enabled=False,
                last_attempt=now,
                last_status="expired",
                last_error="misfire: grace period exceeded (expired)",
                next_run=None,
                pending_occurrence_run_id=None,
                pending_occurrence_scheduled_at=None,
            )
            with suppress(JobLookupError):
                self._scheduler.remove_job(current.id)
            self._persist(self._tasks[task.id])
        self._consecutive_failures.pop(task.id, None)
        logger.info("task %s expired due to misfire policy", task.id)

    def _fire(
        self,
        task: ScheduledTask,
        occurrence_run_id: Optional[str] = None,
        scheduled_at: Optional[int] = None,
        manual: bool = False,
    ) -> None:
        """Record delivery success separately from failures; never blindly retry.

        ``manual=True``（run_now）使用独立台账语义：不推进 next_run、
        不消耗 run_count、不改变 enabled/退避状态。
        """
        with self._lock:
            if task.id in self._running:
                raise ValidationError("task is already running")
            if task.id not in self._tasks:
                return
            self._running.add(task.id)
        if not self._acquire_claim(task.id):
            with self._lock:
                self._running.discard(task.id)
            self._record_claim_failure(task.id)
            raise ValidationError("task is already running")
        # S4：执行期间续约租约，避免长任务超过 900s 后被恢复扫描误回收。
        claim_heartbeat = self._start_claim_heartbeat(task.id)
        # ── Phase 1：槽位级认领（at-most-once）──────────────────────────
        # begin() 返回 None 表示该槽位已完成/跳过/未知或正被其它执行者持有：
        # 放弃本次触发，不写 last_status、不发通知。数据库故障时 fail-open
        # （继续执行，但不写槽位账本）。
        occurrence_active = False
        is_scheduled_fire = occurrence_run_id is not None
        if self._occurrence_repository is not None:
            if occurrence_run_id is None:
                scheduled_at = int(time.time() * 1000)
                occurrence_run_id = f"{task.id}:manual:{scheduled_at}"
            elif scheduled_at is None:
                scheduled_at = int(time.time() * 1000)
            try:
                occurrence = self._occurrence_repository.begin(
                    task.id, scheduled_at, run_id=occurrence_run_id
                )
            except Exception:  # noqa: BLE001 — 账本故障 fail-open
                logger.exception(
                    "task %s: occurrence claim failed (continuing without ledger)",
                    task.id,
                )
                occurrence_run_id = None
                scheduled_at = None
            else:
                if occurrence is None:
                    with self._lock:
                        self._running.discard(task.id)
                    # 提前返回路径也必须停止心跳线程，否则每触发一次泄漏
                    # 一个守护线程并持续抢写锁（review H1）。
                    if claim_heartbeat is not None:
                        claim_heartbeat.set()
                    self._release_claim(task.id)
                    logger.info(
                        "task %s: slot %s already handled; skipping duplicate fire",
                        task.id, occurrence_run_id,
                    )
                    if is_scheduled_fire:
                        # 该槽位已终态（completed/skipped/missed/unknown）：
                        # 清掉持久化的 pending 槽位并恢复常规 cron 节奏。
                        self._clear_pending_occurrence(task.id)
                    return
                occurrence_active = True
        # ── B2 advance-before-execute（前端已支持 last_status='running' 渲染）──
        try:
            if self._repository is not None:
                self._repository.set_last_status_running(
                    task.id, allow_disabled=manual
                )
        except Exception:  # noqa: BLE001 — advance 失败不得阻断执行
            logger.debug("advance-before-execute failed for %s", task.id, exc_info=True)
        # ── B2 ledger begin（认领成功之后才记行，避免 phantom row） ──
        from backend.services.scheduler_ledger_bridge import bridge_begin_run

        ledger_run_id = bridge_begin_run(task.id, task.name, task.session_id)
        error = None
        outcome_message_id: Optional[str] = None
        outcome_duration_ms: Optional[int] = None
        try:
            if not self._session_repo_exists(task.session_id):
                error = "Target session no longer exists. Select a valid session before retrying."
            elif task.mode == "execute":
                if self._executor is None:
                    # 启动期 ChatService 尚未装配：降级到 deliver，保证用户提醒
                    # 不丢（方案 §3.8）。
                    logger.warning(
                        "task %s is mode='execute' but no executor injected; "
                        "degrading to deliver",
                        task.id,
                    )
                    self._message_repo.insert(
                        session_id=task.session_id, role="system", content=task.content,
                        created_at=int(time.time() * 1000),
                    )
                else:
                    outcome = self._executor(task)
                    outcome_message_id = outcome.message_id
                    outcome_duration_ms = outcome.duration_ms
                    if outcome.status == "failed":
                        error = outcome.error or "Execution failed"
                    else:
                        logger.info(
                            "task %s executed in %dms (message=%s)",
                            task.id, outcome.duration_ms, outcome.message_id,
                        )
            else:
                self._message_repo.insert(
                    session_id=task.session_id, role="system", content=task.content,
                    created_at=int(time.time() * 1000),
                )
                logger.info("task %s fired into session %s", task.id, task.session_id)
        except Exception:  # noqa: BLE001 — failed delivery is persisted and shown in UI
            logger.exception("task %s fire failed", task.id)
            error = "Delivery failed. Check the target session and backend logs before retrying."
        finally:
            try:
                self._record_run(
                    task, error,
                    message_id=outcome_message_id, duration_ms=outcome_duration_ms,
                    occurrence_run_id=(
                        occurrence_run_id if occurrence_active else None
                    ),
                    occurrence_scheduled_at=(
                        scheduled_at if occurrence_active else None
                    ),
                    manual=manual,
                )
            finally:
                if occurrence_active and occurrence_run_id is not None:
                    try:
                        self._occurrence_repository.finish(
                            occurrence_run_id,
                            status=STATUS_FAILED if error else STATUS_COMPLETED,
                            error=error,
                        )
                    except Exception:  # noqa: BLE001 — 收尾失败留待诊断
                        logger.exception(
                            "task %s: occurrence finish failed", task.id
                        )
                # ── B2 ledger finish ──
                from backend.services.scheduler_ledger_bridge import bridge_finish_run

                bridge_finish_run(ledger_run_id, error, outcome_duration_ms)
                if claim_heartbeat is not None:
                    claim_heartbeat.set()
                with self._lock:
                    self._running.discard(task.id)
                self._release_claim(task.id)
                if self._observe_incident(task, error, manual):
                    self._push_notification(task, error)

    def _acquire_claim(self, task_id: str) -> bool:
        """SQL 级单飞认领（TEC M0.4）。

        进程内的 ``self._running`` 只能防本进程重入；SQL 认领额外覆盖
        "多实例 / 上次进程崩溃后认领残留"场景。认领失败时返回 False，
        调用方按"已在运行"处理。

        SQLite 不可用时降级为"不认领但继续执行"——可用性优先，进程内
        的 ``_running`` 仍能挡住同进程重入。
        """
        if self._repository is None:
            return True
        try:
            return self._repository.try_claim(
                task_id, lease_seconds=SCHEDULED_TASK_CLAIM_LEASE_SECONDS
            )
        except Exception:  # noqa: BLE001 — 认领失败不得阻断定时任务
            logger.exception("task %s: SQL claim failed, firing without claim", task_id)
            return True

    def _release_claim(self, task_id: str) -> None:
        """释放 SQL 认领（触发结束或失败时调用）。"""
        if self._repository is None:
            return
        try:
            self._repository.release_claim(task_id)
        except Exception:  # noqa: BLE001 — 释放失败留给崩溃恢复扫描兜底
            logger.exception("task %s: SQL claim release failed", task_id)

    def _observe_incident(
        self, task: ScheduledTask, error: Optional[str], manual: bool
    ) -> bool:
        """S7：按 (task, 错误签名) 聚合失败，决定是否推送终态通知。

        手动触发总是通知；自动触发的同签名失败在冷却期内只首次/24h 提醒。
        事故追踪失败时 fail-open（照常通知）。
        """
        try:
            from backend.services.scheduler_incidents import (
                get_scheduler_incident_tracker,
            )

            tracker = get_scheduler_incident_tracker()
            if manual:
                return True
            if error:
                return tracker.observe_failure(task.id, error)
            tracker.observe_success(task.id)
            return True
        except Exception:  # noqa: BLE001 — 事故追踪失败不得阻断通知
            logger.debug("incident tracking failed for %s", task.id, exc_info=True)
            return True

    def _push_notification(self, task: ScheduledTask, error: Optional[str]) -> None:
        """持久化定时任务终态通知到 outbox（TEC v2 G4）。

        原实现写入内存 ``_pending_notifications`` deque，进程重启即丢；
        新实现通过 ``notification_outbox.push_scheduled_notification`` 持久化，
        由 Electron 通过 ``GET /scheduled/notifications/pending`` 拉取。
        """
        from backend.services.notification_outbox import push_scheduled_notification

        try:
            push_scheduled_notification(
                task_id=task.id,
                task_name=task.name,
                session_id=task.session_id,
                error=error,
            )
        except Exception:  # noqa: BLE001 — 通知写入失败不得阻断定时任务
            logger.exception("task %s: outbox push failed", task.id)

    def list_occurrences(
        self,
        task_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """只读槽位账本查询（诊断 / API）。"""
        if self._occurrence_repository is None:
            return []
        try:
            return self._occurrence_repository.list_recent(
                task_id=task_id, limit=limit
            )
        except Exception:  # noqa: BLE001 — 查询失败返回空列表
            logger.exception("list_occurrences failed")
            return []

    def get_doctor_snapshot(self) -> Dict[str, Any]:
        """只读诊断快照（TEC v2 G7），供 ``GET /scheduled/doctor`` 回答"为什么没跑"。

        聚合：任务总数/启用数/禁用数、APScheduler 作业数、最近 misfire 跳过、
        最近 SQL 认领失败、接下来 24 小时内将 fire 的任务列表。
        不涉及执行路径、不返回 prompt / content 等载荷。
        """
        from datetime import timedelta

        with self._lock:
            tasks_snapshot = list(self._tasks.values())
            misfire_log_snapshot = list(self._misfire_log)
            claim_failures_snapshot = list(self._claim_failures)
            # B2 T7：暴露连续失败计数 + 当前正在运行的任务 ID
            consecutive_failures_snapshot = dict(self._consecutive_failures)
            currently_running = list(self._running)

        enabled_tasks = [t for t in tasks_snapshot if t.enabled]
        disabled_tasks = [t for t in tasks_snapshot if not t.enabled]

        # APScheduler 作业数（线程安全）。
        try:
            apscheduler_jobs = len(self._scheduler.get_jobs())
        except Exception:  # noqa: BLE001 — scheduler 未启动时降级
            apscheduler_jobs = 0

        # 接下来 24 小时内将 fire 的任务（next_run 为 epoch ms）。
        now_ms = int(time.time() * 1000)
        window_end_ms = now_ms + int(timedelta(hours=24).total_seconds() * 1000)
        next_fires: List[Dict[str, Any]] = []
        for t in enabled_tasks:
            if t.next_run is None:
                continue
            if now_ms <= t.next_run <= window_end_ms:
                try:
                    next_run_iso = datetime.fromtimestamp(
                        t.next_run / 1000, tz=_UTC
                    ).isoformat()
                except (OSError, OverflowError, ValueError):
                    continue
                next_fires.append({
                    "task_id": t.id,
                    "task_name": t.name,
                    "next_run": next_run_iso,
                    "in_next_5m": (t.next_run - now_ms) <= 5 * 60 * 1000,
                })
        next_fires.sort(key=lambda x: x["next_run"])

        # Phase 1：槽位账本诊断（最近 20 条 + 状态计数）。
        recent_occurrences: List[Dict[str, Any]] = []
        occurrence_status_counts: Dict[str, int] = {}
        if self._occurrence_repository is not None:
            try:
                recent_occurrences = self._occurrence_repository.list_recent(limit=20)
                occurrence_status_counts = (
                    self._occurrence_repository.counts_by_status()
                )
            except Exception:  # noqa: BLE001 — 诊断失败不影响快照
                logger.debug("occurrence snapshot failed", exc_info=True)

        incidents: List[Dict[str, Any]] = []
        try:
            from backend.services.scheduler_incidents import (
                get_scheduler_incident_tracker,
            )

            incidents = get_scheduler_incident_tracker().snapshot()
        except Exception:  # noqa: BLE001 — 诊断失败不影响快照
            logger.debug("incident snapshot failed", exc_info=True)

        return {
            "scheduler_started": self.is_running(),
            "executor_injected": self._executor is not None,
            "total_tasks": len(tasks_snapshot),
            "enabled_tasks": len(enabled_tasks),
            "disabled_tasks": len(disabled_tasks),
            "apscheduler_jobs": apscheduler_jobs,
            "misfire_log": misfire_log_snapshot,
            "claim_failures": claim_failures_snapshot,
            "next_fires": next_fires,
            # B2 T7：连续失败计数 + 当前运行中任务
            "consecutive_failures_snapshot": consecutive_failures_snapshot,
            "currently_running": currently_running,
            # Phase 1：occurrence 账本
            "recent_occurrences": recent_occurrences,
            "occurrence_status_counts": occurrence_status_counts,
            "incidents": incidents,
        }

    def _record_run(
        self,
        task: ScheduledTask,
        error: Optional[str] = None,
        *,
        message_id: Optional[str] = None,
        duration_ms: Optional[int] = None,
        occurrence_run_id: Optional[str] = None,
        occurrence_scheduled_at: Optional[int] = None,
        manual: bool = False,
    ) -> None:
        if manual:
            # S5：手动触发独立台账 —— 只记录本次结果，不推进计划节奏、
            # 不消耗 run_count、不改变 enabled/退避/pending 槽位。
            with self._lock:
                current = self._tasks.get(task.id)
                if current is None:
                    return
                now = int(time.time() * 1000)
                updated = replace(
                    current,
                    last_attempt=now,
                    last_status="succeeded" if not error else "failed",
                    last_error=error,
                    last_run=(now if not error else current.last_run),
                    last_result_message_id=message_id,
                    last_duration_ms=duration_ms,
                )
                self._tasks[task.id] = updated
                self._persist(updated)
            if not error:
                _notify_goal_watcher_task_succeeded(task.id)  # G25：TASK 条件事件
            return
        with self._lock:
            if task.id not in self._tasks:
                return
            current = self._tasks[task.id]
            now = int(time.time() * 1000)
            new_run_count = current.run_count if error else current.run_count + 1
            budget_reached = (
                error is None
                and current.max_runs is not None
                and new_run_count >= current.max_runs
            )

            if error:
                # TEC M4.3：连续失败计数 + 指数退避。
                consecutive = self._consecutive_failures.get(task.id, 0) + 1
                self._consecutive_failures[task.id] = consecutive

                if current.type == "recurring" and consecutive < RETRY_MAX_ATTEMPTS:
                    backoff_ms = _compute_backoff(consecutive - 1)
                    next_run = now + backoff_ms
                    enabled = current.enabled
                    annotated_error = (
                        f"{error} [retry {consecutive}/{RETRY_MAX_ATTEMPTS},"
                        f" backoff {backoff_ms // 1000}s]"
                    )
                else:
                    # one-shot 失败 / recurring 超过重试上限：禁用。
                    next_run = None
                    enabled = False
                    if consecutive >= RETRY_MAX_ATTEMPTS:
                        annotated_error = (
                            f"{error} [max retries {RETRY_MAX_ATTEMPTS} exceeded]"
                        )
                    else:
                        annotated_error = error
                updated = replace(
                    current,
                    enabled=enabled,
                    last_attempt=now,
                    last_status="failed",
                    last_error=annotated_error,
                    last_run=current.last_run,
                    next_run=next_run,
                    run_count=new_run_count,
                    last_result_message_id=message_id,
                    last_duration_ms=duration_ms,
                    # 退避重试沿用原槽位；禁用/一次性失败则清空。
                    pending_occurrence_run_id=(
                        occurrence_run_id if enabled else None
                    ),
                    pending_occurrence_scheduled_at=(
                        occurrence_scheduled_at if enabled else None
                    ),
                )
                self._tasks[task.id] = updated
                if enabled and current.type == "recurring" and next_run is not None:
                    # TEC Phase 0 fix：退避必须真正重排作业，而不只是改字段。
                    self._schedule_retry(updated, next_run)
                elif not enabled:
                    with suppress(JobLookupError):
                        self._scheduler.remove_job(current.id)
            else:
                # 成功：清零连续失败计数，回到正常 cron 调度。
                self._consecutive_failures.pop(task.id, None)
                enabled = (
                    (current.enabled and not budget_reached)
                    if current.type == "recurring"
                    else False
                )
                self._tasks[task.id] = replace(
                    current,
                    enabled=enabled,
                    last_attempt=now,
                    last_status="succeeded",
                    last_error=None,
                    last_run=now,
                    next_run=self._next_run_for(
                        current.schedule,
                        enabled,
                        task_id=current.id,
                        timezone_name=current.timezone,
                    ),
                    run_count=new_run_count,
                    last_result_message_id=message_id,
                    last_duration_ms=duration_ms,
                    pending_occurrence_run_id=None,
                    pending_occurrence_scheduled_at=None,
                )
                if current.type == "once" or budget_reached:
                    with suppress(JobLookupError):
                        self._scheduler.remove_job(current.id)
                elif self._tasks[task.id].enabled:
                    # 若本次是退避重试，成功后恢复常规 cron 节奏。
                    self._restore_cron_if_retry(self._tasks[task.id])
            self._persist(self._tasks[task.id])
        if not error:
            _notify_goal_watcher_task_succeeded(task.id)  # G25：TASK 条件事件

    # ---------- persistence ----------

    def _persist(self, task: ScheduledTask) -> None:
        """Write one task through to durable storage."""
        if self._repository is not None:
            self._repository.upsert(task.to_dict())
        else:
            self._save_to_disk()

    def _persist_delete(self, task_id: str) -> None:
        if self._repository is not None:
            self._repository.delete(task_id)
        else:
            self._save_to_disk()

    def _load_from_repo(self) -> None:
        assert self._repository is not None
        for item in self._repository.list_all():
            try:
                task = ScheduledTask.from_dict(item)
                self._tasks[task.id] = task
            except Exception:  # noqa: BLE001 — 单条坏数据不得阻断启动
                logger.warning("skipping malformed scheduled_tasks row: %s", item)

    def _migrate_from_json(self) -> None:
        """Import the legacy JSON store once, then leave it in place as backup.

        Idempotent: the ``scheduler_migrations`` row is the marker, not table
        emptiness — a user who deletes every task would otherwise have them
        resurrected from the stale JSON on the next restart.
        """
        assert self._repository is not None
        source = str(self._store_path)
        if self._repository.has_migrated(source) or not self._store_path.exists():
            return
        try:
            raw = json.loads(self._store_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("scheduled_tasks.json unreadable, starting empty: %s", exc)
            self._repository.mark_migrated(source, 0, int(time.time() * 1000))
            return
        if raw.get("version", 1) != SCHEMA_VERSION:
            logger.warning(
                "scheduled_tasks.json schema=%s, expected %s, ignoring",
                raw.get("version", 1), SCHEMA_VERSION,
            )
            self._repository.mark_migrated(source, 0, int(time.time() * 1000))
            return
        importable: List[Dict[str, Any]] = []
        for item in raw.get("tasks", []):
            try:
                ScheduledTask.from_dict(item)
            except Exception:  # noqa: BLE001
                logger.warning("skipping malformed task entry: %s", item)
                continue
            importable.append(item)
        imported = self._repository.bulk_upsert(importable)
        self._repository.mark_migrated(source, imported, int(time.time() * 1000))
        logger.info("migrated %d scheduled tasks from JSON to SQLite", imported)

    def _load_from_disk(self) -> None:
        if not self._store_path.exists():
            return
        try:
            raw = json.loads(self._store_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("scheduled_tasks.json unreadable, starting empty: %s", exc)
            return
        version = raw.get("version", 1)
        if version != SCHEMA_VERSION:
            logger.warning(
                "scheduled_tasks.json schema=%s, expected %s, ignoring", version, SCHEMA_VERSION
            )
            return
        for item in raw.get("tasks", []):
            try:
                task = ScheduledTask.from_dict(item)
                self._tasks[task.id] = task
            except Exception:  # noqa: BLE001
                logger.warning("skipping malformed task entry: %s", item)

    def _save_to_disk(self) -> None:
        self._store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": SCHEMA_VERSION,
            "tasks": [t.to_dict() for t in self._tasks.values()],
        }
        tmp = self._store_path.with_suffix(self._store_path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._store_path)


_global_service: Optional[SchedulerService] = None


def get_scheduler_service() -> Optional[SchedulerService]:
    """Return the process-wide SchedulerService if it has been initialised."""
    return _global_service


def init_scheduler_service(
    store_path: Path,
    message_repo: Any,
    session_repo: Any,
    db: Any = None,
    misfire_policy: Optional[MisfirePolicy] = None,
) -> SchedulerService:
    """Initialise the global service. Must be called once during app startup."""
    global _global_service
    _global_service = SchedulerService(
        store_path=store_path,
        message_repo=message_repo,
        session_repo=session_repo,
        db=db,
        misfire_policy=misfire_policy,
    )
    return _global_service
