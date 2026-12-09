"""Off-Peak 闲时任务业务逻辑层。

职责：
- CRUD 管理（创建/查询/取消/删除）
- 调度集成（被 AutonomousGoalScheduler 调用执行 dispatch）
- 执行委托（通过注入的 chat_executor 把任务 prompt 发到会话的聊天管道）

chat_executor 由装配期（main.py lifespan）注入，保持六边形边界：
``backend.services`` 不直接依赖 ``backend.application.services.chat_service``。
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import contextmanager, suppress
from typing import Any, Awaitable, Callable, Iterator, List, Optional

from backend.data.off_peak_repository import (
    PRIORITY_HEAD_START_SECONDS,
    OffPeakRepository,
)
from backend.domain.capacity import CapacityGroup
from backend.domain.execution_conditions import IdleLevel
from backend.domain.off_peak import (
    FAILURE_KIND_PERMANENT,
    MAX_QUEUED_PER_SESSION,
    OffPeakStatus,
    OffPeakTask,
    create_off_peak_task,
    reset_off_peak_turn,
    set_off_peak_turn,
)
from backend.domain.time_utils import utc_now
from backend.services.capacity import get_capacity_coordinator
from backend.services.off_peak_failure import (
    PERMANENT,
    classify_off_peak_failure,
)
from backend.services.resource_monitor import is_resource_available

logger = logging.getLogger(__name__)


class OffPeakBudgetExceededError(RuntimeError):
    """单次执行超出时间/token 预算（requeue 续跑，不直接判失败）。"""


#: 执行期间续约 claim 租约的间隔（租约 600s，留足余量）。
CLAIM_RENEW_INTERVAL_SECONDS = 200.0

#: O10：闲时任务所属的容量组。
CAPACITY_GROUP_OFF_PEAK = CapacityGroup.OFF_PEAK.value


@contextmanager
def off_peak_execution() -> Iterator[None]:
    """标记当前 asyncio 任务为闲时执行轮（ContextVar 隔离并发）。

    domain 层只提供 ContextVar 原语；contextmanager 包装放在服务层，
    保持 domain 零外部依赖契约。
    """
    token = set_off_peak_turn()
    try:
        yield
    finally:
        reset_off_peak_turn(token)

#: chat 执行器契约：
#: ``async (session_id, prompt, resume_session, title) -> Optional[str]``。
#: 成功返回实际执行任务的会话 ID（``resume_session=False`` 时为新建会话），
#: 抛异常触发重试/失败流转。
ChatExecutor = Callable[[str, str, bool, str], Awaitable[Optional[str]]]


class OffPeakService:
    """Off-Peak 闲时任务服务。"""

    def __init__(
        self,
        repo: Optional[OffPeakRepository] = None,
        chat_executor: Optional[ChatExecutor] = None,
    ) -> None:
        self.repo = repo or OffPeakRepository()
        self._chat_executor = chat_executor
        # O8：本进程在飞任务句柄（task_id → asyncio.Task），供 RUNNING 取消。
        self._running_tasks: dict = {}
        self._running_sessions: dict = {}

    def set_chat_executor(self, executor: ChatExecutor) -> None:
        """装配期注入 chat 执行器（main.py 在拿到 ChatService 后调用）。"""
        self._chat_executor = executor

    def create_task(
        self,
        session_id: str,
        title: str,
        prompt: str,
        idle_level_required: IdleLevel = IdleLevel.DEEP,
        resume_session: bool = False,
        max_retries: int = 3,
        priority: int = 0,
        max_runtime_seconds: Optional[int] = None,
        max_tokens: Optional[int] = None,
        enforce_queue_limit: bool = False,
    ) -> OffPeakTask:
        """创建新的闲时任务。

        O11：按内容去重键（会话 + 规范化 prompt）合并——同内容已有
        QUEUED 任务时复用该行并更新执行参数（"最新胜"）；已有 RUNNING
        任务时直接返回在飞任务（观察者合并），不重复排队。

        ``enforce_queue_limit=True`` 时在**同一事务**内完成去重合并与
        QUEUED 上限检查（O4），并发提交不会绕过上限；超限抛
        :class:`OffPeakQueueFullError`。
        """
        task = create_off_peak_task(
            session_id=session_id,
            title=title,
            prompt=prompt,
            idle_level_required=idle_level_required,
            resume_session=resume_session,
            max_retries=max_retries,
            priority=priority,
            max_runtime_seconds=max_runtime_seconds,
            max_tokens=max_tokens,
        )
        return self.repo.create_or_touch(
            task,
            max_queued=(
                MAX_QUEUED_PER_SESSION if enforce_queue_limit else None
            ),
        )

    def get_task(self, task_id: str) -> Optional[OffPeakTask]:
        """查询单个任务。"""
        return self.repo.get(task_id)

    def list_tasks(
        self,
        session_id: str,
        status: Optional[OffPeakStatus] = None,
        limit: int = 50,
    ) -> List[OffPeakTask]:
        """按会话列出任务。"""
        return self.repo.list_by_session(session_id, status=status, limit=limit)

    def list_all_tasks(
        self,
        status: Optional[OffPeakStatus] = None,
        limit: int = 50,
    ) -> List[OffPeakTask]:
        """跨会话列出任务（任务中心 / 诊断用）。"""
        return self.repo.list_all(status=status, limit=limit)

    def cancel_task(self, task_id: str) -> bool:
        """取消任务（仅 QUEUED 状态）。"""
        return self.repo.cancel(task_id)

    async def cancel_task_async(self, task_id: str) -> bool:
        """取消 QUEUED 或本进程 RUNNING 的任务（O8）。

        RUNNING 走协作取消：取消本地 asyncio 任务，执行体退出后由
        ``_execute_task`` 收口为 cancelled；其它实例持有的任务不在这里
        强杀（返回 False），避免双实例下一边取消一边继续产生副作用。
        """
        if self.repo.cancel(task_id):
            return True
        task = self._running_tasks.get(task_id)
        if task is not None and not task.done():
            task.cancel()
            return True
        return self.repo.cancel_running_owned(task_id)

    def cancel_session_tasks(self, session_id: str) -> int:
        """J7：会话删除/Stop 时级联取消该会话的闲时任务（排队 + 本进程运行中）。"""
        cancelled = 0
        for task_id, owner in list(self._running_sessions.items()):
            if owner != session_id:
                continue
            running = self._running_tasks.get(task_id)
            if running is not None and not running.done():
                try:
                    running.get_loop().call_soon_threadsafe(running.cancel)
                    cancelled += 1
                except RuntimeError:  # pragma: no cover — loop 已关闭
                    logger.debug("off-peak task loop closed task=%s", task_id)
            elif self.repo.cancel_running_owned(task_id):
                cancelled += 1
        for task in self.repo.list_by_session(
            session_id, status=OffPeakStatus.QUEUED, limit=200
        ):
            if self.repo.cancel(task.task_id):
                cancelled += 1
        if cancelled:
            logger.info(
                "off-peak session cascade: cancelled %d task(s) of session=%s",
                cancelled,
                session_id,
            )
        return cancelled

    def describe_tasks(
        self,
        tasks: List[OffPeakTask],
        idle_level: Optional[IdleLevel] = None,
    ) -> List[dict]:
        """给任务列表补充等待原因/队列位次/下次可运行时间（O9）。"""
        if idle_level is None:
            try:
                from backend.services.idle_detector import get_idle_detector

                idle_level = get_idle_detector().get_idle_level()
            except Exception:  # noqa: BLE001 — 诊断信息不可用时按 NONE
                idle_level = IdleLevel.NONE
        idle_order = {
            IdleLevel.NONE: 0,
            IdleLevel.SHORT: 1,
            IdleLevel.DEEP: 2,
        }
        queued = self.repo.list_all(
            status=OffPeakStatus.QUEUED, limit=200
        )
        ordered = sorted(
            queued,
            key=lambda item: item.created_at.timestamp()
            - float(item.priority) * PRIORITY_HEAD_START_SECONDS,
        )
        positions = {
            item.task_id: index + 1 for index, item in enumerate(ordered)
        }
        resource_ok = is_resource_available()
        capacity_ok = self._has_capacity()
        now = utc_now()
        result: List[dict] = []
        for task in tasks:
            data = task.to_dict()
            data["wait_reason"] = None
            data["queue_position"] = positions.get(task.task_id)
            data["next_eligible_at"] = None
            if task.status is OffPeakStatus.QUEUED:
                if task.next_retry_at is not None and task.next_retry_at > now:
                    data["wait_reason"] = "backoff"
                    data["next_eligible_at"] = task.next_retry_at.isoformat()
                elif (
                    idle_order.get(task.idle_level_required, 0)
                    > idle_order.get(idle_level, 0)
                ):
                    data["wait_reason"] = "idle_required"
                elif not resource_ok:
                    data["wait_reason"] = "resource"
                elif capacity_ok is False:
                    # O10：容量组预留槽已满（兄弟组不可借用）。
                    data["wait_reason"] = "capacity"
                else:
                    data["wait_reason"] = "queued"
            result.append(data)
        return result

    def delete_task(self, task_id: str) -> bool:
        """删除任务（仅终态）。"""
        return self.repo.delete(task_id)

    async def dispatch_due_tasks(
        self,
        idle_level: IdleLevel,
        limit: int = 2,
    ) -> List[OffPeakTask]:
        """调度满足 idle level 的排队任务。

        由 AutonomousGoalScheduler 定期调用。返回本次实际 claim 的任务列表。

        O1：每轮先回收租约过期的 running 任务（进程卡死，不消耗重试）。
        O2：系统资源压力高于阈值时本轮不领取新任务（不消耗重试）。
        O6：同批任务并发执行，避免一个长任务阻塞整个调度轮。
        O10：闲时任务占用 ``off_peak`` 容量组的预留槽（兄弟组不可借用）；
        槽位不足时本轮少领或不领，任务留在队列里不消耗重试次数。
        """
        try:
            self.repo.recover_stale_claims()
        except Exception:  # noqa: BLE001 — 回收失败不阻断调度
            logger.warning("off-peak stale claim recovery failed", exc_info=True)

        if not is_resource_available():
            logger.info(
                "off-peak dispatch skipped: system resource pressure high"
            )
            return []

        slots = self._acquire_capacity_slots(limit)
        if not slots:
            logger.info("off-peak dispatch skipped: capacity group exhausted")
            return []

        claimed = self.repo.claim_due(idle_level=idle_level, limit=len(slots))
        # 多领的槽位还回去（队列里没那么多可领的任务）。
        for lease in slots[len(claimed):]:
            get_capacity_coordinator().release(lease)
        slots = slots[: len(claimed)]
        if not claimed:
            return []
        await asyncio.gather(
            *(
                self._execute_task(task, lease)
                # 已按 len(claimed) 截断 slots，两侧等长；strict= 属 py3.10+，
                # release/win7（3.8）不可用。
                for task, lease in zip(claimed, slots)  # noqa: B905
            ),
            return_exceptions=True,
        )
        return claimed

    def _has_capacity(self) -> Optional[bool]:
        """O10：闲时容量组是否还有空槽；``None`` 表示未知（DB 不可用）。"""
        try:
            return get_capacity_coordinator().has_capacity(CAPACITY_GROUP_OFF_PEAK)
        except Exception:  # noqa: BLE001 — 诊断信息不可用时按"未知"处理
            logger.debug("off-peak capacity check failed", exc_info=True)
            return None

    def _acquire_capacity_slots(self, limit: int) -> List[Any]:
        """O10：按容量组预留槽占用 ``min(limit, 可用槽)`` 个槽位。"""
        coordinator = get_capacity_coordinator()
        slots: List[Any] = []
        for _ in range(max(0, int(limit))):
            lease, denial = coordinator.acquire(CAPACITY_GROUP_OFF_PEAK)
            if lease is None:
                if denial is not None:
                    logger.info(
                        "off-peak capacity denied: reason=%s detail=%s",
                        denial.reason,
                        denial.detail,
                    )
                break
            slots.append(lease)
        return slots

    async def _execute_task(self, task: OffPeakTask, lease: Any = None) -> None:
        """执行任务并维持 claim 租约（review H2：长任务不被误回收）。

        执行超过租约（600s）而没有续约时，调度 tick 会把任务回收为 queued
        并再次 claim，导致同一任务并发执行两次。这里在后台每 200s 续约。
        """
        current = asyncio.current_task()
        if current is not None:
            self._running_tasks[task.task_id] = current
            self._running_sessions[task.task_id] = task.session_id
        job_id, registry = self._register_off_peak_job(task)
        if job_id and registry and current is not None:
            try:
                registry.attach_task(job_id, current)
                registry.record_output(job_id, f"[start] {task.title}")
            except Exception:  # noqa: BLE001 — 作业视图失败不影响执行
                logger.debug("off-peak job attach failed", exc_info=True)
        renewal = asyncio.create_task(
            self._renew_claim_loop(task.task_id, job_id),
            name=f"off-peak-lease-{task.task_id}",
        )
        try:
            await self._execute_task_inner(task)
        except asyncio.CancelledError:
            # O8：用户取消（本地任务被 cancel）→ 收口为 cancelled。
            try:
                self.repo.cancel_running_owned(task.task_id)
            except Exception:  # noqa: BLE001 — 取消失败留给 stale 回收
                logger.debug(
                    "off-peak cancel settlement failed task=%s",
                    task.task_id,
                    exc_info=True,
                )
            self._settle_off_peak_job(job_id, registry, task, cancelled=True)
            raise
        else:
            self._settle_off_peak_job(job_id, registry, task, cancelled=False)
        finally:
            self._running_tasks.pop(task.task_id, None)
            self._running_sessions.pop(task.task_id, None)
            renewal.cancel()
            with suppress(asyncio.CancelledError):
                await renewal
            # O10：归还容量槽（未落库的租约由协调器忽略）。
            get_capacity_coordinator().release(lease)

    def _register_off_peak_job(self, task: OffPeakTask):
        """J8：把闲时任务执行登记进 JobRegistry（统一进度/输出/取消视图）。"""
        try:
            from backend.domain.job import JobKind, JobSpec
            from backend.services.job_registry import get_job_registry

            registry = get_job_registry()
            job_id = registry.register(
                JobSpec(
                    kind=JobKind.OFF_PEAK,
                    label=str(task.title or task.task_id),
                    owner_session_id=task.session_id,
                    metadata={"task_id": task.task_id},
                )
            )
            return job_id, registry
        except Exception:  # noqa: BLE001 — 作业视图失败不影响任务执行
            logger.debug("off-peak job registration failed", exc_info=True)
            return None, None

    def _settle_off_peak_job(
        self,
        job_id: Optional[str],
        registry: Any,
        task: OffPeakTask,
        *,
        cancelled: bool,
    ) -> None:
        if not job_id or registry is None:
            return
        try:
            if cancelled:
                registry.record_output(job_id, "[cancelled]")
                registry.kill(job_id, "cancelled", cause="caller")
                return
            current = self.repo.get(task.task_id)
            status = current.status if current else None
            if status is OffPeakStatus.COMPLETED:
                registry.record_output(job_id, "[completed]")
                registry.complete(job_id, "off-peak task completed")
            elif status is OffPeakStatus.CANCELLED:
                registry.record_output(job_id, "[cancelled]")
                registry.kill(job_id, "cancelled", cause="caller")
            else:
                registry.record_output(job_id, "[failed]")
                registry.fail(
                    job_id,
                    (current.error if current else None)
                    or "off-peak attempt failed",
                )
        except Exception:  # noqa: BLE001 — 作业视图收口失败不影响任务
            logger.debug("off-peak job settlement failed", exc_info=True)

    async def _renew_claim_loop(
        self, task_id: str, job_id: Optional[str] = None
    ) -> None:
        while True:
            await asyncio.sleep(CLAIM_RENEW_INTERVAL_SECONDS)
            try:
                self.repo.renew_claim(task_id)
                if job_id:
                    from backend.services.job_registry import get_job_registry

                    get_job_registry().record_progress(
                        job_id, reason="lease_renew"
                    )
            except Exception:  # noqa: BLE001 — 续约失败留给 stale 回收兜底
                logger.debug(
                    "off-peak claim renew failed task=%s", task_id, exc_info=True
                )

    async def _execute_task_inner(self, task: OffPeakTask) -> None:
        """执行单个闲时任务。

        委托给装配期注入的 ``chat_executor``。
        成功即标记 COMPLETED；抛异常触发重试计数 + 超限时落 FAILED。
        终态写入持久化 outbox（TEC v2 G4），进程重启后通知不丢。
        每次执行（含重试）在 ``task_run_ledger`` 独立记一对 begin/finish-fail
        （TEC v2 B2），便于事后归因与可观测。

        O3：``max_runtime_seconds`` 超时与 ``max_tokens`` 超限都不直接判失败，
        而是走 retry 退避重排（连续超限才落 FAILED）。
        O5：执行轮标记 ``off_peak_execution``，工具层据此拒绝递归派生子任务。
        """
        executor = self._chat_executor
        ledger_run_id = self._begin_ledger_run(task)
        if executor is None:
            logger.warning(
                "Off-peak task %s skipped: no chat_executor configured",
                task.task_id,
            )
            self.repo.mark_failed(task.task_id, "no chat executor configured")
            self._end_ledger_run(ledger_run_id, error="no chat executor configured")
            self._notify(task, "no chat executor configured")
            return

        started_ms = int(time.time() * 1000)
        try:
            with off_peak_execution():
                coroutine = executor(
                    task.session_id,
                    task.prompt,
                    task.resume_session,
                    task.title,
                )
                if task.max_runtime_seconds:
                    result_session_id = await asyncio.wait_for(
                        coroutine, timeout=float(task.max_runtime_seconds)
                    )
                else:
                    result_session_id = await coroutine
            if task.max_tokens:
                used = self._session_tokens_since(
                    result_session_id or task.session_id, started_ms
                )
                if used > int(task.max_tokens):
                    raise OffPeakBudgetExceededError(
                        f"token budget exceeded: {used} > {task.max_tokens}"
                    )
            self.repo.mark_completed(
                task.task_id, result_session_id=result_session_id
            )
            logger.info(
                "Off-peak task %s completed (session=%s)",
                task.task_id,
                result_session_id or task.session_id,
            )
            self._end_ledger_run(ledger_run_id, error=None)
            self._notify(task, None)
        except OffPeakBudgetExceededError as exc:
            self._handle_retryable_failure(task, str(exc), ledger_run_id)
        except asyncio.TimeoutError:  # noqa: UP041 — py3.10 与内置 TimeoutError 不同
            self._handle_retryable_failure(
                task,
                f"runtime budget exceeded (>{task.max_runtime_seconds}s)",
                ledger_run_id,
            )
        except Exception as exc:
            # O12：permanent（凭证/权限类）直接终态，不消耗重试预算。
            if classify_off_peak_failure(exc) == PERMANENT:
                self._handle_permanent_failure(task, str(exc), ledger_run_id)
            else:
                self._handle_retryable_failure(task, str(exc), ledger_run_id)

    def _handle_permanent_failure(
        self,
        task: OffPeakTask,
        message: str,
        ledger_run_id: Optional[str],
    ) -> None:
        """O12：重试无意义的失败 —— 直接 FAILED，标记 failure_kind。"""
        logger.warning(
            "Off-peak task %s permanently failed: %s", task.task_id, message
        )
        self.repo.mark_failed(
            task.task_id, message, failure_kind=FAILURE_KIND_PERMANENT
        )
        self._end_ledger_run(ledger_run_id, error=message)
        self._notify(task, message)

    def _handle_retryable_failure(
        self,
        task: OffPeakTask,
        message: str,
        ledger_run_id: Optional[str],
    ) -> None:
        """失败/超预算：未达重试上限则退避重排，超限才落 FAILED 并通知。"""
        logger.warning("Off-peak task %s failed: %s", task.task_id, message)
        new_count = self.repo.increment_retry(task.task_id, error=message)
        if new_count < 0:
            # MEDIUM-4 修正：只在终态失败时发通知，重试中的异常不打扰用户。
            # 且 outbox id 是确定性的（按 task_id），成功 push 会 REPLACE
            # 之前的失败行 —— 若任务后续重试成功，用户看到成功通知是合理的。
            self.repo.mark_failed(task.task_id, message)
            self._end_ledger_run(ledger_run_id, error=message)
            self._notify(task, message)
        else:
            # 重试中：本次尝试失败但任务未终态，仍然在 ledger 留下记录。
            self._end_ledger_run(ledger_run_id, error=message)

    @staticmethod
    def _session_tokens_since(session_id: str, since_ms: int) -> int:
        """读取会话自 since_ms 起的 token 用量（失败 fail-open 返 0）。"""
        try:
            from backend.services.usage_tracker import UsageTracker

            return int(UsageTracker().session_usage_since(session_id, since_ms))
        except Exception:  # noqa: BLE001 — 预算读取失败不阻断任务
            logger.debug("off-peak token budget read failed", exc_info=True)
            return 0

    # ─── Ledger helpers（B2 per-attempt 接线）────────────────────────────

    @staticmethod
    def _begin_ledger_run(task: OffPeakTask) -> Optional[str]:
        """在 ``task_run_ledger`` 记录本次尝试开始；ledger 不可用时静默降级。"""
        try:
            from backend.services.task_core import TaskKind
            from backend.services.task_core.run_ledger import get_task_run_ledger

            ledger = get_task_run_ledger()
            if ledger is None:
                return None
            return ledger.begin(
                TaskKind.OFF_PEAK,
                task.title or task.task_id,
                session_id=task.session_id,
            )
        except Exception:  # noqa: BLE001 — ledger 故障不得阻断任务执行
            logger.debug("off-peak ledger begin failed", exc_info=True)
            return None

    @staticmethod
    def _end_ledger_run(run_id: Optional[str], *, error: Optional[str]) -> None:
        """在 ``task_run_ledger`` 记录本次尝试终态；ledger 不可用时静默降级。"""
        if run_id is None:
            return
        try:
            from backend.services.task_core import TaskState
            from backend.services.task_core.run_ledger import get_task_run_ledger

            ledger = get_task_run_ledger()
            if ledger is None:
                return
            if error is None:
                ledger.finish(run_id, TaskState.COMPLETED)
            else:
                ledger.fail(run_id, error)
        except Exception:  # noqa: BLE001 — ledger 故障不得阻断任务执行
            logger.debug("off-peak ledger end failed", exc_info=True)

    @staticmethod
    def _notify(task: OffPeakTask, error: Optional[str]) -> None:
        """写入闲时任务终态通知到 outbox（失败不阻断任务流）。"""
        try:
            from backend.services.notification_outbox import push_off_peak_notification

            push_off_peak_notification(
                task_id=task.task_id,
                title=task.title,
                error=error,
            )
        except Exception:  # noqa: BLE001 — 通知写入失败不得阻断任务流
            logger.exception("Off-peak task %s: outbox push failed", task.task_id)

    def recover_interrupted(self) -> List[str]:
        """启动时恢复被中断的任务。

        应在 backend/main.py lifespan 中调用。
        """
        return self.repo.recover_interrupted()

    def requeue_task(self, task_id: str) -> Optional[OffPeakTask]:
        """复活 FAILED 任务（O12 死信重排）。

        重置重试计数与失败分类后重新入队；非 FAILED 或不存在返回 None，
        由路由层区分 404 / 409。
        """
        current = self.repo.get(task_id)
        if current is None or current.status is not OffPeakStatus.FAILED:
            return None
        if not self.repo.requeue(task_id):
            return None
        logger.info("Off-peak task %s requeued from failed", task_id)
        return self.repo.get(task_id)


_off_peak_service: Optional[OffPeakService] = None


def get_off_peak_service() -> OffPeakService:
    """获取全局 OffPeakService 实例。"""
    global _off_peak_service
    if _off_peak_service is None:
        _off_peak_service = OffPeakService()
    return _off_peak_service


def init_off_peak_service(
    chat_executor: Optional[ChatExecutor] = None,
    recover: bool = True,
) -> OffPeakService:
    """初始化全局 OffPeakService（在 lifespan 中调用）。

    Phase 3：``recover=False`` 供 follower 实例使用——"进程崩溃"类恢复
    假设没有其他活实例，重叠窗口内会把 leader 的在飞任务误回收。
    """
    global _off_peak_service
    _off_peak_service = OffPeakService(chat_executor=chat_executor)
    recovered = _off_peak_service.recover_interrupted() if recover else []
    if recovered:
        logger.info("Recovered %d interrupted off-peak tasks", len(recovered))
    return _off_peak_service
