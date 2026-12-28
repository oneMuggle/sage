"""
闲时自主目标执行系统 — 调度器集成

AutonomousGoalScheduler:
- 定期扫描 pending 目标
- 检查时间窗口
- 自动启动符合条件的目标
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Optional

from backend.domain.autonomous_goals import GoalStatus
from backend.domain.execution_conditions import TriggerMode
from backend.services.condition_evaluator import ConditionEvaluator
from backend.services.goal_service import GoalConcurrencyLimitError, GoalService
from backend.services.idle_detector import IdleDetector, get_idle_detector
from backend.services.job_registry import get_job_registry
from backend.services.time_window_manager import TimeWindowManager
from backend.utils.timezones import utc_now

logger = logging.getLogger(__name__)

#: G13：RUNNING 目标完成度长期不动的提醒阈值。
PROGRESS_REMINDER_STALE_SECONDS = 6 * 3600
#: G13：同一目标两次进度提醒的最小间隔（去抖，避免重复打扰）。
PROGRESS_REMINDER_DEBOUNCE_SECONDS = 24 * 3600


class AutonomousGoalScheduler:
    """自主目标调度器

    职责：
    1. 定期扫描 pending 状态的目标
    2. 检查当前是否在目标配置的时间窗口内
    3. 如果条件满足，自动启动目标执行
    """

    def __init__(
        self,
        goal_service: Optional[GoalService] = None,
        time_window_manager: Optional[TimeWindowManager] = None,
        idle_detector: Optional[IdleDetector] = None,
        condition_evaluator: Optional[ConditionEvaluator] = None,
    ) -> None:
        self.goal_service = goal_service or GoalService(
            job_registry=get_job_registry()
        )
        self.time_window_mgr = time_window_manager or TimeWindowManager()
        self.idle_detector = idle_detector or get_idle_detector()
        # ConditionEvaluator 延迟构建（需要 goal_service 引用）
        self.condition_evaluator = condition_evaluator or ConditionEvaluator(
            idle_detector=self.idle_detector,
            time_window_manager=self.time_window_mgr,
            goal_service=self.goal_service,
        )
        # 单飞：APScheduler 的 _dispatch 是 fire-and-forget，max_instances
        # 无法串行化主循环里的 _check_goals；上一轮仍在 await 闲时任务时
        # 下一跳必须跳过，否则 dispatch 重入 → 同一任务并发执行（review H2）。
        self._check_inflight = False

    async def check_and_start_pending_goals(self) -> int:
        """
        检查并启动所有符合条件的 pending 目标

        逻辑：
        - IMMEDIATE 模式：检查时间窗口（现有行为）
        - CONDITIONAL 模式：评估 execution_conditions（AND 语义）
        - Off-Peak：dispatch 满足 idle level 的闲时任务

        返回：本次启动的目标数量
        """
        started_count = 0

        # G12：先把 recoverable_at 到期的 USAGE_LIMITED 目标放回 PENDING，
        # 让它们与本轮 pending 扫描同步参与启动判定（不自动续跑失败语义）。
        self._restore_usage_limited()

        # v56 A4：唤醒屏障已满足的 WAITING 目标（无循环停泊时的悬空兜底）。
        self._resolve_met_waits()

        # 先扫描 pending 目标，再 dispatch 闲时任务（O6：避免长闲时任务
        # 推迟本轮目标启动）。
        pending_goals = await self.goal_service.list_goals(
            status=GoalStatus.PENDING, limit=100
        )

        if not pending_goals:
            logger.debug("No pending autonomous goals found")
            started_count += await self._dispatch_off_peak_tasks()
            self._sweep_stale_progress_reminders()  # G13
            return started_count

        for goal in pending_goals:
            try:
                should_start = False
                reason = ""

                if goal.trigger_mode == TriggerMode.CONDITIONAL:
                    if not goal.execution_conditions:
                        logger.warning(
                            "Conditional goal %s has no execution conditions; "
                            "keeping it pending",
                            goal.id,
                        )
                        continue
                    # 条件模式：评估 execution_conditions（异步版 — NO_ACTIVE_TASKS
                    # 需要 await goal_service.list_goals）
                    if await self.condition_evaluator.evaluate_all_async(
                        goal.execution_conditions
                    ):
                        should_start = True
                        reason = "all conditions satisfied"
                    else:
                        reason = "conditions not met"
                elif self.time_window_mgr.should_execute_now(goal):
                    should_start = True
                    reason = "within time window"
                else:
                    reason = "not in time window"

                if should_start:
                    logger.info(
                        f"Auto-starting goal {goal.id} ({goal.name}): {reason}"
                    )
                    await self.goal_service.start_execution(goal.id)
                    started_count += 1
                else:
                    logger.debug(
                        f"Goal {goal.id} ({goal.name}): {reason}, skipping"
                    )
            except GoalConcurrencyLimitError as e:
                logger.debug("Goal %s deferred: %s", goal.id, e)
                continue
            except Exception as e:
                logger.error(f"Failed to auto-start goal {goal.id}: {e}")
                continue

        if started_count > 0:
            logger.info(f"Auto-started {started_count} autonomous goal(s)")

        # 目标扫描完成后 dispatch 闲时任务。
        started_count += await self._dispatch_off_peak_tasks()
        self._sweep_stale_progress_reminders()  # G13
        return started_count

    def _restore_usage_limited(self) -> int:
        """G12：把到期的 USAGE_LIMITED 目标恢复为 PENDING（fail-open）。"""
        try:
            restore = getattr(self.goal_service, "restore_due_usage_limited", None)
            if restore is None:
                return 0
            restored = int(restore() or 0)
            if restored:
                logger.info(
                    "usage-limited goals restored to pending: %d", restored
                )
            return restored
        except Exception as exc:  # noqa: BLE001 — 恢复失败不拖垮调度 tick
            logger.warning("usage-limited restore failed (ignored): %s", exc)
            return 0

    def _resolve_met_waits(self) -> int:
        """v56 A4：唤醒屏障已满足的 WAITING 目标（fail-open）。"""
        try:
            resolver = getattr(self.goal_service, "resolve_met_waits", None)
            if resolver is None:
                return 0
            resolved = int(resolver() or 0)
            if resolved:
                logger.info("waiting goals resolved to pending: %d", resolved)
            return resolved
        except Exception as exc:  # noqa: BLE001 — 恢复失败不拖垮调度 tick
            logger.warning("waiting goal resolve failed (ignored): %s", exc)
            return 0

    def _sweep_stale_progress_reminders(self) -> int:
        """G13：对完成度长期不动的 RUNNING 目标推送进度提醒（fail-open）。

        完成度在 ``_execute_loop`` 中变化时才刷新 ``progress_updated_at``；
        超过阈值未变化即提醒一次，``progress_reminded_at`` 做 24h 去抖。
        """
        try:
            from backend.data.goal_repository import GoalRepository
            from backend.services.notification_outbox import (
                push_goal_progress_notification,
            )

            repo = GoalRepository()
            now = utc_now()
            stale_cutoff = (
                now - timedelta(seconds=PROGRESS_REMINDER_STALE_SECONDS)
            ).isoformat()
            reminded_cutoff = (
                now - timedelta(seconds=PROGRESS_REMINDER_DEBOUNCE_SECONDS)
            ).isoformat()
            goals = repo.find_stale_progress_goals(
                stale_cutoff, reminded_cutoff
            )
            for goal in goals:
                push_goal_progress_notification(goal)
                repo.mark_progress_reminded(goal.id, now.isoformat())
            if goals:
                logger.info(
                    "progress reminders pushed: %d goal(s)", len(goals)
                )
            return len(goals)
        except Exception as exc:  # noqa: BLE001 — 提醒失败不影响调度
            logger.debug("progress reminder sweep failed: %s", exc)
            return 0

    async def _dispatch_off_peak_tasks(self) -> int:
        """Dispatch 满足 idle level 的 Off-Peak 闲时任务。"""
        try:
            from backend.services.off_peak_service import get_off_peak_service

            service = get_off_peak_service()
            idle_level = self.idle_detector.get_idle_level()
            claimed = await service.dispatch_due_tasks(idle_level=idle_level)
            return len(claimed)
        except Exception as exc:
            logger.debug("Off-peak dispatch skipped: %s", exc)
            return 0

    async def run_scheduler_tick(self) -> None:
        """单飞执行一次调度检查（上一轮未结束时跳过本次 tick）。

        APScheduler 回调是 fire-and-forget，_dispatch 返回即认为实例结束，
        ``max_instances`` 无法阻止主循环里的并发重入；本方法提供显式单飞。
        """
        if self._check_inflight:
            logger.info(
                "autonomous goal scheduler tick skipped "
                "(previous tick still running)"
            )
            return
        self._check_inflight = True
        try:
            await self.check_and_start_pending_goals()
        except Exception as e:  # noqa: BLE001 — tick 异常不拖垮调度线程
            logger.error(f"Autonomous goal scheduler check failed: {e}")
        finally:
            self._check_inflight = False

    def register_to_scheduler(
        self,
        scheduler_service,
        cron_expr: str = "*/5 * * * *",
        loop: Optional[asyncio.AbstractEventLoop] = None,
    ) -> None:
        """
        注册到 APScheduler

        Args:
            scheduler_service: SchedulerService 实例
            cron_expr: 检查频率，默认每 5 分钟
            loop: 后端主事件循环。APScheduler 回调跑在它的工作线程里；
                必须把检查协程投递回主循环执行，否则 ``start_execution``
                用 ``create_task`` 挂在临时 loop 上，``asyncio.run`` 返回时
                任务会被一并取消（目标卡在 RUNNING 等 lease 过期）。
        """
        async def _check_goals():
            """定期任务回调（单飞：上一轮未结束时跳过本次 tick）"""
            await self.run_scheduler_tick()

        def _dispatch() -> None:
            """APScheduler 线程入口：把协程投递到主事件循环。"""
            if loop is not None and loop.is_running():
                try:
                    future = asyncio.run_coroutine_threadsafe(
                        _check_goals(), loop
                    )
                except RuntimeError:
                    logger.debug(
                        "autonomous goal scheduler: main loop closed, skip tick"
                    )
                    return

                def _log_exception(fut) -> None:
                    try:
                        exc = fut.exception()
                    except Exception:  # noqa: BLE001 — 取消等状态不记录
                        return
                    if exc is not None:
                        logger.error(
                            "Autonomous goal scheduler check failed: %s", exc
                        )

                future.add_done_callback(_log_exception)
                return
            # 兜底：无主循环引用（测试 / 异常装配路径）。此路径下
            # start_execution 的 task 会随临时 loop 关闭被取消，仅作降级。
            logger.warning(
                "autonomous goal scheduler: no main loop provided; "
                "running check in a temporary event loop"
            )
            asyncio.run(_check_goals())

        # 使用 register_system_task 注册
        scheduler_service.register_system_task(
            name="autonomous_goals_checker",
            fn=_dispatch,
            cron_expr=cron_expr,
        )
        logger.info(f"Autonomous goal scheduler registered (cron: {cron_expr})")


# ─── 全局实例（可选） ───────────────────────────────────────────────────

_autonomous_scheduler: Optional[AutonomousGoalScheduler] = None


def get_autonomous_scheduler() -> AutonomousGoalScheduler:
    """获取全局调度器实例"""
    global _autonomous_scheduler
    if _autonomous_scheduler is None:
        _autonomous_scheduler = AutonomousGoalScheduler()
    return _autonomous_scheduler
