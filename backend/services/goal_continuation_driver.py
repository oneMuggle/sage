# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""会话内目标续跑驱动（TEC M1，G5 最大缺口）。

对标 deepseek ``goal-round-driver`` / ZCode ``continueActiveTargetIfIdle``：
当某会话的聊天回合结束（run_status 由 running 落定）时，如果该会话挂着
一条 ``active`` 的 ``session_target``，就自动再跑目标的一轮，直到目标完成、
预算耗尽、或用户重新开始对话（用户回合优先，驱动让路）。

关键设计（见 docs/plans/2026-12-02_task-execution-core.md D1/D2/D3）：
- **durable phase**（session_target.phase，落库）与 **process-local armed**
  （本驱动的 ``_armed``，重启即清空）分离：进程重启/会话分叉绝不自动继承
  续跑权，必须由人再次显式 ``arm``（resume）。
- **会话级单飞认领**：同一会话同一时刻只有一轮续跑在跑（``try_claim`` CAS）。
- **用户优先**：``notify_user_run_started`` 让驱动在当轮结束后不再调度下一轮；
  调度前也会检查 ``sessions.run_status``，避免与进行中的用户回合抢会话。
- 每跑一轮就 ``heartbeat_lease`` 续约（goal + session_target 双 lease）。
- 一轮返回 ``continued`` 且仍 armed / active 时，短暂停顿后自调度下一轮，
  直到 complete / 预算 paused / 用户活动打断。

本驱动为进程内单例；``get_continuation_driver()`` 取用。
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import Callable, Dict, Optional, Set

from backend.data.session_target_repository import SessionTargetRepository
from backend.domain.autonomous_goals import GoalStatus
from backend.domain.session_target import (
    BLOCKED_AFTER_CONSECUTIVE_ROUNDS,
    PHASE_BLOCKED,
    PHASE_COMPLETE,
    PHASE_PAUSED,
    SessionTarget,
)
from backend.services.goal_service import GoalService

logger = logging.getLogger(__name__)

#: 一轮续跑返回这些结果时停止本会话的自动连跑。
#: usage_limited：目标已收口 USAGE_LIMITED，由调度器在 recoverable_at
#: 到期后回 PENDING 自动重启，不需要会话驱动连跑。
#: v56：deferred（时间窗外/执行条件未满足）不在停止集 —— 保持 armed 按
#: 低频轮询等待不可执行期过去（此前 deferred 直接 disarm，续跑永久停摆）。
_STOP_OUTCOMES = ("paused", "failed", "skipped", "usage_limited")


def _resolve_goal_status(goal_id: str) -> Optional[GoalStatus]:
    """从仓储读目标状态；目标不存在时返回 ``None``。"""
    from backend.data.goal_repository import GoalRepository

    goal = GoalRepository().get(goal_id)
    return goal.status if goal is not None else None


class GoalContinuationDriver:
    """会话空闲结算 → 自动续跑目标一轮的驱动器。"""

    def __init__(
        self,
        target_repo: Optional[SessionTargetRepository] = None,
        goal_service_factory: Optional[Callable[[], GoalService]] = None,
        lease_seconds: int = 120,
        poll_seconds: float = 5.0,
        heartbeat_interval: float = 30.0,
        goal_status_resolver: Optional[Callable[[str], Optional[GoalStatus]]] = None,
        deferred_poll_seconds: Optional[float] = None,
    ) -> None:
        self._target_repo = target_repo or SessionTargetRepository()
        self._goal_service_factory = goal_service_factory or GoalService
        self._lease_seconds = lease_seconds
        self._poll_seconds = poll_seconds
        self._heartbeat_interval = heartbeat_interval
        self._goal_status_resolver = goal_status_resolver or _resolve_goal_status
        # v56：deferred（时间窗外/条件未满足）的低频轮询间隔。默认不短于
        # 60s，避免每 5s 反复评估条件；测试可显式传更小值。
        self._deferred_poll_seconds = (
            float(deferred_poll_seconds)
            if deferred_poll_seconds is not None
            else max(float(poll_seconds), 60.0)
        )
        # 进程内授权：仅显式 arm 的会话才会续跑。
        self._armed: Set[str] = set()
        # 用户回合进行中/刚结束的会话，暂时让路。
        self._halted: Set[str] = set()
        # 每会话至多一个在飞的驱动循环。
        self._inflight: Dict[str, asyncio.Task] = {}
        # G17：arm 代际计数 —— arm()/disarm() 递增；在途驱动循环据此判定
        # 自己是否已被新代际取代（disarm 后又 arm 时旧循环须退出）。
        self._generation: Dict[str, int] = {}
        # G17：在飞任务调度时的代际快照（_on_done 据此判断是否需要续调度）。
        self._inflight_generation: Dict[str, int] = {}

    def _bump_generation(self, session_id: str) -> None:
        """G17：推进 arm 代际——旧代际在途驱动循环据此自行退出。"""
        self._generation[session_id] = self._generation.get(session_id, 0) + 1

    # ─── 授权（armed，进程内）──────────────────────────────────────

    def arm(self, session_id: str, goal_id: str) -> SessionTarget:
        """显式授权续跑：落 durable active 记录 + 进程内 arm。"""
        target = self._target_repo.upsert(session_id, goal_id)
        self._armed.add(session_id)
        self._halted.discard(session_id)
        self._bump_generation(session_id)
        logger.info("continuation armed: session=%s goal=%s", session_id, goal_id)
        return target

    def disarm(self, session_id: str) -> None:
        """撤销授权（不删 durable 记录，保留可见性）。"""
        self._armed.discard(session_id)
        self._halted.discard(session_id)
        self._bump_generation(session_id)
        logger.info("continuation disarmed: session=%s", session_id)

    def is_armed(self, session_id: str) -> bool:
        return session_id in self._armed

    def reset(self) -> None:
        """清空全部进程内状态（测试/关停用）。"""
        self._armed.clear()
        self._halted.clear()
        self._inflight.clear()
        self._generation.clear()
        self._inflight_generation.clear()

    # ─── 事件入口 ──────────────────────────────────────────────────

    def notify_session_settled(self, session_id: str) -> None:
        """会话回合结束/空闲结算：若已授权则调度续跑（fire-and-forget）。"""
        self._halted.discard(session_id)
        if not self.is_armed(session_id):
            return
        self._schedule(session_id, delay=0.0)

    def notify_user_run_started(self, session_id: str) -> None:
        """用户开始新回合：让路直到该回合再次结算。"""
        self._halted.add(session_id)

    def continuation_status(self, session_id: str) -> dict:
        target = self._target_repo.get(session_id)
        task = self._inflight.get(session_id)
        return {
            "session_id": session_id,
            "armed": self.is_armed(session_id),
            "halted": session_id in self._halted,
            "inflight": bool(task is not None and not task.done()),
            "target": target.to_dict() if target else None,
        }

    # ─── 内部调度 ──────────────────────────────────────────────────

    def _schedule(self, session_id: str, delay: float) -> None:
        existing = self._inflight.get(session_id)
        if existing is not None and not existing.done():
            return
        try:
            task = asyncio.create_task(self._drive(session_id, delay))
        except RuntimeError:  # 无运行中的事件循环（同步语境）——静默放弃
            logger.debug("continuation: no running loop, skip scheduling %s", session_id)
            return
        self._inflight[session_id] = task
        self._inflight_generation[session_id] = self._generation.get(
            session_id, 0
        )
        task.add_done_callback(lambda t, sid=session_id: self._on_done(sid, t))

    def _on_done(self, session_id: str, task: asyncio.Task) -> None:
        if self._inflight.get(session_id) is task:
            self._inflight.pop(session_id, None)
            scheduled_gen = self._inflight_generation.pop(session_id, None)
            # G17：旧代际任务退出（disarm 后又 arm 的代际变更）而当前仍授权
            # → 续上驱动。此前新 arm 的 _schedule 因 _inflight 冲突被跳过，
            # 不续调度会无人驱动；_inflight 单飞保证不会并存两条循环。
            if (
                scheduled_gen is not None
                and scheduled_gen != self._generation.get(session_id, 0)
                and self.is_armed(session_id)
                and session_id not in self._halted
            ):
                self._schedule(session_id, 0.0)

    async def _drive(self, session_id: str, delay: float) -> None:
        """驱动循环：每轮至多跑一个目标回合，直到终止条件。"""
        try:
            my_gen = self._generation.get(session_id, 0)
            if delay > 0:
                await asyncio.sleep(delay)
            while (
                self.is_armed(session_id)
                and session_id not in self._halted
                and self._generation.get(session_id, 0) == my_gen
            ):
                target = self._target_repo.get(session_id)
                if not self._target_is_runnable(session_id, target):
                    return
                if self._session_is_running(session_id):
                    # 用户回合进行中——让路，等它结算再触发。
                    self._halted.add(session_id)
                    return
                if not self._target_repo.try_claim(session_id, self._lease_seconds):
                    # 已有另一轮在跑（或刚被认领）→ 放弃本次。
                    return
                outcome = await self._run_one_claimed_round(session_id, target.goal_id)
                if outcome == "completed":
                    self._target_repo.set_phase(session_id, PHASE_COMPLETE)
                    self.disarm(session_id)
                    return
                if outcome == "waiting":
                    # G9：等待屏障未满足 —— 保持 armed（不 disarm、不记
                    # blocked），按轮询间隔重试；等待不消耗轮预算。
                    await asyncio.sleep(self._poll_seconds)
                    continue
                if outcome == "deferred":
                    # v56：时间窗外/执行条件未满足 —— 保持 armed 低频轮询，
                    # 等待不可执行期过去（不 disarm）。
                    await asyncio.sleep(self._deferred_poll_seconds)
                    continue
                if outcome == "blocked":
                    if self._record_blocked_round(session_id, target.goal_id):
                        return
                elif outcome in _STOP_OUTCOMES:
                    if outcome in ("paused", "usage_limited"):
                        self._target_repo.set_phase(session_id, PHASE_PAUSED)
                    # failed 已在 run_single_round 写终态；skipped 保持 active
                    self.disarm(session_id)
                    return
                else:
                    self._target_repo.set_blocked_count(session_id, 0)
                self._target_repo.touch_continued(session_id)
                await asyncio.sleep(self._poll_seconds)
        except asyncio.CancelledError:  # pragma: no cover — 关停取消
            raise
        except Exception as e:  # noqa: BLE001 — fire-and-forget 绝不能冒泡
            logger.error("continuation driver crashed for session %s: %s", session_id, e)

    def _record_blocked_round(
        self, session_id: str, goal_id: Optional[str] = None
    ) -> bool:
        """累计一次"本轮无推进"；达到阈值就落 blocked 相位并停手。

        Phase 2：达到阈值时同步把 goal 置为 BLOCKED（``GoalRepository.mark_blocked``）
        并推一条通知；``goal_id`` 缺省（旧测试）时只更新会话相位。
        返回 True 表示已达阈值、驱动应当结束本会话的连跑。
        """
        current = self._target_repo.get(session_id)
        consecutive = (current.consecutive_blocked if current else 0) + 1
        self._target_repo.set_blocked_count(session_id, consecutive)

        if consecutive < BLOCKED_AFTER_CONSECUTIVE_ROUNDS:
            logger.info(
                "continuation blocked round %d/%d (session=%s)",
                consecutive, BLOCKED_AFTER_CONSECUTIVE_ROUNDS, session_id,
            )
            return False

        self._target_repo.set_phase(session_id, PHASE_BLOCKED)
        self.disarm(session_id)
        if goal_id:
            self._mark_goal_blocked(goal_id, consecutive)
        logger.info(
            "continuation blocked after %d consecutive no-progress rounds (session=%s)",
            consecutive, session_id,
        )
        return True

    @staticmethod
    def _mark_goal_blocked(goal_id: str, consecutive: int) -> None:
        """把目标标记 BLOCKED 并推通知（fail-open：同步上下文）。"""
        from backend.data.goal_repository import GoalRepository

        try:
            repo = GoalRepository()
            detail = (
                f"连续 {consecutive} 轮无推进（续跑驱动熔断），已自动阻塞"
            )
            if repo.mark_blocked(goal_id, "no-progress", detail):
                from backend.services.notification_outbox import (
                    push_goal_notification,
                )

                goal = repo.get(goal_id)
                if goal is not None:
                    push_goal_notification(goal)
        except Exception:  # noqa: BLE001 — 熔断标记失败不得拖垮驱动
            logger.debug(
                "goal %s: mark_blocked failed", goal_id, exc_info=True
            )

    #: 目标处于这些状态时不再自动续轮。
    _NON_EXECUTABLE_STATUSES = frozenset(
        {
            GoalStatus.BLOCKED,
            GoalStatus.DISARMED,
            GoalStatus.AWAITING_ACCEPTANCE,
            GoalStatus.COMPLETED,
            GoalStatus.FAILED,
            GoalStatus.CANCELLED,
        }
    )

    def _target_is_runnable(
        self, session_id: str, target: Optional[SessionTarget]
    ) -> bool:
        """目标是否仍可续跑。

        目标被 BLOCKED / DISARMED / 进入终态时不再自动续轮，并解除本会话
        的续跑授权（进程内 armed）。
        """
        if target is None or not target.is_active:
            return False
        if self._goal_is_non_executable(target.goal_id):
            self.disarm(session_id)
            return False
        return True

    def _goal_is_non_executable(self, goal_id: str) -> bool:
        """检查目标是否处于不可执行状态（BLOCKED/DISARMED/终态）。

        目标不存在（``None``）同样视为不可执行——已经没有东西可跑了。
        """
        status = self._goal_status_resolver(goal_id)
        if status is None:
            return True
        return status in self._NON_EXECUTABLE_STATUSES

    async def _run_one_claimed_round(self, session_id: str, goal_id: str) -> str:
        """在已认领会话的前提下跑一轮，返回 run_single_round 结果。"""
        heartbeat = asyncio.create_task(self._heartbeat(session_id, goal_id))
        try:
            service = self._goal_service_factory()
            return await service.run_single_round(goal_id)
        except Exception as e:  # noqa: BLE001 — 单轮异常不拖垮驱动
            logger.error(
                "continuation round error (session=%s goal=%s): %s",
                session_id, goal_id, e,
            )
            return "failed"
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
            self._target_repo.release_claim(session_id)

    async def _heartbeat(self, session_id: str, goal_id: str) -> None:
        """轮次期间续约双 lease，防止被 recovery 回收。"""
        from backend.data.goal_repository import GoalRepository

        goal_repo = GoalRepository()
        while True:
            await asyncio.sleep(self._heartbeat_interval)
            with suppress(Exception):
                self._target_repo.heartbeat_lease(session_id, self._lease_seconds)
            with suppress(Exception):
                goal_repo.heartbeat_lease(goal_id, self._lease_seconds)

    def _session_is_running(self, session_id: str) -> bool:
        from backend.data.session_repo import SessionRepository

        session = SessionRepository().get(session_id)
        return bool(
            session is not None
            and getattr(session, "run_status", None) == "running"
        )


_driver: Optional[GoalContinuationDriver] = None


def get_continuation_driver() -> GoalContinuationDriver:
    """取进程内单例驱动。"""
    global _driver
    if _driver is None:
        _driver = GoalContinuationDriver()
    return _driver


def reset_continuation_driver() -> None:
    """重置单例（测试用）。"""
    global _driver
    _driver = None
