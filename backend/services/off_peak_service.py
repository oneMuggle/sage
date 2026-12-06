"""Off-Peak 闲时任务业务逻辑层。

职责：
- CRUD 管理（创建/查询/取消/删除）
- 调度集成（被 AutonomousGoalScheduler 调用执行 dispatch）
- 执行委托（通过注入的 chat_executor 把任务 prompt 发到会话的聊天管道）

chat_executor 由装配期（main.py lifespan）注入，保持六边形边界：
``backend.services`` 不直接依赖 ``backend.application.services.chat_service``。
"""

from __future__ import annotations

import logging
from typing import Awaitable, Callable, List, Optional

from backend.data.off_peak_repository import OffPeakRepository
from backend.domain.execution_conditions import IdleLevel
from backend.domain.off_peak import (
    OffPeakStatus,
    OffPeakTask,
    create_off_peak_task,
)

logger = logging.getLogger(__name__)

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
    ) -> OffPeakTask:
        """创建新的闲时任务。

        同会话同标题已有 QUEUED 任务时复用该行并更新执行参数（"最新胜"），
        避免 LLM 重试/重复提交导致同一任务被排多次。``priority`` 越大越先调度。
        """
        existing = self.repo.find_queued_by_title(session_id, title)
        if existing is not None:
            updated = self.repo.update_queued(
                existing.task_id,
                prompt,
                idle_level_required,
                resume_session,
                max_retries,
                priority=priority,
            )
            if updated:
                refreshed = self.repo.get(existing.task_id)
                if refreshed is not None:
                    logger.info(
                        "Off-peak task deduped: session=%s title=%s task=%s",
                        session_id, title, existing.task_id,
                    )
                    return refreshed

        task = create_off_peak_task(
            session_id=session_id,
            title=title,
            prompt=prompt,
            idle_level_required=idle_level_required,
            resume_session=resume_session,
            max_retries=max_retries,
            priority=priority,
        )
        return self.repo.create(task)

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

    def delete_task(self, task_id: str) -> bool:
        """删除任务（仅终态）。"""
        return self.repo.delete(task_id)

    async def dispatch_due_tasks(
        self,
        idle_level: IdleLevel,
        limit: int = 2,
    ) -> List[OffPeakTask]:
        """调度满足 idle level 的排队任务。

        由 AutonomousGoalScheduler 定期调用。
        返回本次实际 claim 的任务列表。
        """
        claimed = self.repo.claim_due(idle_level=idle_level, limit=limit)
        for task in claimed:
            await self._execute_task(task)
        return claimed

    async def _execute_task(self, task: OffPeakTask) -> None:
        """执行单个闲时任务。

        委托给装配期注入的 ``chat_executor``。
        成功即标记 COMPLETED；抛异常触发重试计数 + 超限时落 FAILED。
        终态写入持久化 outbox（TEC v2 G4），进程重启后通知不丢。
        每次执行（含重试）在 ``task_run_ledger`` 独立记一对 begin/finish-fail
        （TEC v2 B2），便于事后归因与可观测。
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

        try:
            result_session_id = await executor(
                task.session_id,
                task.prompt,
                task.resume_session,
                task.title,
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
        except Exception as exc:
            logger.warning("Off-peak task %s failed: %s", task.task_id, exc)
            new_count = self.repo.increment_retry(task.task_id)
            if new_count < 0:
                # MEDIUM-4 修正：只在终态失败时发通知，重试中的异常不打扰用户。
                # 且 outbox id 是确定性的（按 task_id），成功 push 会 REPLACE
                # 之前的失败行 —— 若任务后续重试成功，用户看到成功通知是合理的。
                self.repo.mark_failed(task.task_id, str(exc))
                self._end_ledger_run(ledger_run_id, error=str(exc))
                self._notify(task, str(exc))
            else:
                # 重试中：本次尝试失败但任务未终态，仍然在 ledger 留下记录。
                self._end_ledger_run(ledger_run_id, error=str(exc))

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
