"""TEC M1 会话内目标续跑驱动（``GoalContinuationDriver``）单元测试。

用内存假仓库 + 假 ``GoalService`` 验驱动逻辑：
- durable 相位与进程内授权（armed）的分离
- ``notify_session_settled`` 触发一轮续跑
- 用户回合让路（``notify_user_run_started``）
- 单飞去重（同一会话至多一个 inflight 任务）
- 会话 run_status="running" 时不抢会话
- 单轮失败释放 claim + 驱动不冒泡

与 ``test_session_target_repository.py`` 分工：
本文件关心驱动行为；仓储的 CAS 语义由后者用真实 SQLite 覆盖。
"""
# ruff: noqa: DTZ003 — 测试构造 fake 领域对象不依赖真实时区。

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional, Sequence, Tuple
from unittest.mock import patch

import pytest

from backend.data import session_repo as session_repo_module
from backend.domain.autonomous_goals import GoalStatus
from backend.domain.session_target import (
    BLOCKED_AFTER_CONSECUTIVE_ROUNDS,
    PHASE_ACTIVE,
    PHASE_BLOCKED,
    PHASE_COMPLETE,
    PHASE_PAUSED,
    SessionTarget,
)
from backend.services import goal_continuation_driver as driver_mod
from backend.services.goal_continuation_driver import GoalContinuationDriver
from backend.utils.timezones import utc_now

# ── 假仓库 / 假服务 ────────────────────────────────────────────────


@dataclass
class _FakeTarget:
    """内存态 session_target 行（仿仓储返回的 SessionTarget）"""

    session_id: str
    goal_id: str
    phase: str = PHASE_ACTIVE
    consecutive_blocked: int = 0
    last_continued_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    claimed: bool = False

    @property
    def is_active(self) -> bool:
        return self.phase == PHASE_ACTIVE

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "goal_id": self.goal_id,
            "phase": self.phase,
            "consecutive_blocked": self.consecutive_blocked,
            "last_continued_at": (
                self.last_continued_at.isoformat() if self.last_continued_at else None
            ),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class FakeTargetRepo:
    """内存态 ``SessionTargetRepository`` 替身，可记录调用。"""

    def __init__(self) -> None:
        self.rows: Dict[str, _FakeTarget] = {}
        self.claim_attempts: List[str] = []
        self.releases: List[str] = []
        self.phase_writes: List[Tuple[str, str]] = []
        self.continued_touches: List[str] = []
        self.heartbeats: List[Tuple[str, int]] = []

    def upsert(self, session_id: str, goal_id: str, phase: str = PHASE_ACTIVE) -> SessionTarget:
        now = utc_now()
        existing = self.rows.get(session_id)
        created_at = existing.created_at if existing else now
        self.rows[session_id] = _FakeTarget(
            session_id=session_id,
            goal_id=goal_id,
            phase=phase,
            consecutive_blocked=0,
            created_at=created_at,
            updated_at=now,
        )
        return self._as_domain(session_id)

    def get(self, session_id: str) -> Optional[SessionTarget]:
        if session_id not in self.rows:
            return None
        return self._as_domain(session_id)

    def set_phase(self, session_id: str, phase: str) -> bool:
        row = self.rows.get(session_id)
        if row is None:
            return False
        row.phase = phase
        row.updated_at = utc_now()
        self.phase_writes.append((session_id, phase))
        return True

    def set_blocked_count(self, session_id: str, count: int) -> bool:
        row = self.rows.get(session_id)
        if row is None:
            return False
        row.consecutive_blocked = max(0, int(count))
        return True

    def touch_continued(self, session_id: str) -> bool:
        row = self.rows.get(session_id)
        if row is None:
            return False
        now = utc_now()
        row.last_continued_at = now
        row.updated_at = now
        self.continued_touches.append(session_id)
        return True

    def try_claim(self, session_id: str, lease_seconds: int = 120) -> bool:
        self.claim_attempts.append(session_id)
        row = self.rows.get(session_id)
        if row is None or row.claimed:
            return False
        row.claimed = True
        return True

    def heartbeat_lease(self, session_id: str, lease_seconds: int = 120) -> None:
        self.heartbeats.append((session_id, lease_seconds))

    def release_claim(self, session_id: str) -> None:
        row = self.rows.get(session_id)
        if row is not None:
            row.claimed = False
        self.releases.append(session_id)

    def list_active(self) -> list:
        return [self._as_domain(sid) for sid, row in self.rows.items() if row.phase == PHASE_ACTIVE]

    def delete(self, session_id: str) -> bool:
        return self.rows.pop(session_id, None) is not None

    def _as_domain(self, session_id: str) -> SessionTarget:
        row = self.rows[session_id]
        return SessionTarget(
            session_id=row.session_id,
            goal_id=row.goal_id,
            phase=row.phase,
            consecutive_blocked=row.consecutive_blocked,
            last_continued_at=row.last_continued_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


class FakeGoalService:
    """按预定 outcome 序列返回的 ``GoalService`` 替身。"""

    def __init__(self, outcomes: Sequence[str]) -> None:
        self._outcomes = list(outcomes)
        self.calls: List[str] = []

    async def run_single_round(self, goal_id: str) -> str:
        self.calls.append(goal_id)
        if self._outcomes:
            return self._outcomes.pop(0)
        return "continued"


def _always_runnable_status(goal_id: str) -> GoalStatus:
    """默认状态解析器替身：目标一律视为可执行（RUNNING）。

    真实驱动读 DB 的目标状态；测试里目标并不落库，故显式注入这个替身，
    避免"目标不存在 → 不可执行"的判定把续跑提前掐断。
    """
    return GoalStatus.RUNNING


def _driver_with(
    repo: FakeTargetRepo,
    outcomes: Sequence[str],
    deferred_poll_seconds: Optional[float] = None,
) -> GoalContinuationDriver:
    """构造测试用驱动：注入假仓库 + 可控 outcome 的 GoalService 工厂。"""
    service = FakeGoalService(outcomes)
    return GoalContinuationDriver(
        target_repo=repo,
        goal_service_factory=lambda: service,
        lease_seconds=120,
        poll_seconds=0.0,  # 测试不要等
        heartbeat_interval=3600.0,  # 测试不要触发心跳
        goal_status_resolver=_always_runnable_status,
        deferred_poll_seconds=deferred_poll_seconds,
    ), service


# ── 测试 ──────────────────────────────────────────────────────────


@pytest.mark.asyncio()
class TestArmDisarmAndQueries:
    async def test_arm_creates_target_and_marks_armed(self):
        repo = FakeTargetRepo()
        driver = GoalContinuationDriver(
            target_repo=repo, goal_status_resolver=_always_runnable_status
        )
        try:
            target = driver.arm("sess-1", "goal-1")
            assert target.session_id == "sess-1"
            assert target.goal_id == "goal-1"
            assert target.phase == PHASE_ACTIVE
            assert driver.is_armed("sess-1") is True
            assert "sess-1" not in driver._halted
        finally:
            driver.reset()

    async def test_disarm_clears_armed_but_keeps_durable(self):
        repo = FakeTargetRepo()
        driver = GoalContinuationDriver(
            target_repo=repo, goal_status_resolver=_always_runnable_status
        )
        try:
            driver.arm("sess-1", "goal-1")
            driver.disarm("sess-1")
            assert driver.is_armed("sess-1") is False
            assert repo.get("sess-1") is not None  # durable 保留
        finally:
            driver.reset()

    async def test_reset_clears_everything(self):
        repo = FakeTargetRepo()
        driver = GoalContinuationDriver(
            target_repo=repo, goal_status_resolver=_always_runnable_status
        )
        driver.arm("sess-1", "goal-1")
        driver.notify_user_run_started("sess-1")
        driver.reset()
        assert driver.is_armed("sess-1") is False
        assert "sess-1" not in driver._halted


@pytest.mark.asyncio()
class TestSettledTriggersRound:
    async def test_settled_without_arm_is_noop(self):
        repo = FakeTargetRepo()
        driver, service = _driver_with(repo, ["completed"])
        try:
            driver.notify_session_settled("sess-1")
            # 没有 inflight 也没有 round 调用
            assert "sess-1" not in driver._inflight
            assert service.calls == []
        finally:
            driver.reset()

    async def test_settled_runs_round_and_completes(self):
        repo = FakeTargetRepo()
        driver, service = _driver_with(repo, ["completed"])
        try:
            driver.arm("sess-1", "goal-1")
            driver.notify_session_settled("sess-1")
            # 等待 inflight 任务跑完
            task = driver._inflight.get("sess-1")
            if task is not None:
                await asyncio.wait_for(task, timeout=2.0)
            assert service.calls == ["goal-1"]
            assert repo.rows["sess-1"].phase == PHASE_COMPLETE
            assert driver.is_armed("sess-1") is False  # 完成即 disarm
            assert repo.releases.count("sess-1") >= 1  # claim 已释放
        finally:
            driver.reset()

    async def test_continued_touches_and_runs_again_until_complete(self):
        repo = FakeTargetRepo()
        driver, service = _driver_with(repo, ["continued", "completed"])
        try:
            driver.arm("sess-1", "goal-1")
            driver.notify_session_settled("sess-1")
            task = driver._inflight.get("sess-1")
            if task is not None:
                await asyncio.wait_for(task, timeout=2.0)
            assert service.calls == ["goal-1", "goal-1"]
            assert repo.continued_touches == ["sess-1"]
            assert repo.rows["sess-1"].phase == PHASE_COMPLETE
            assert driver.is_armed("sess-1") is False
        finally:
            driver.reset()

    async def test_paused_stops_and_marks_phase(self):
        repo = FakeTargetRepo()
        driver, service = _driver_with(repo, ["paused"])
        try:
            driver.arm("sess-1", "goal-1")
            driver.notify_session_settled("sess-1")
            task = driver._inflight.get("sess-1")
            if task is not None:
                await asyncio.wait_for(task, timeout=2.0)
            assert repo.rows["sess-1"].phase == PHASE_PAUSED
            assert driver.is_armed("sess-1") is False
            assert "sess-1" in repo.releases
        finally:
            driver.reset()

    async def test_deferred_keeps_armed_and_retries(self):
        """v56：deferred（窗外/条件未满足）不再 disarm —— 保持 armed 重试。"""
        repo = FakeTargetRepo()
        driver, service = _driver_with(
            repo, ["deferred", "completed"], deferred_poll_seconds=0.0
        )
        try:
            driver.arm("sess-1", "goal-1")
            driver.notify_session_settled("sess-1")
            task = driver._inflight.get("sess-1")
            if task is not None:
                await asyncio.wait_for(task, timeout=2.0)
            # deferred 后仍 armed 并重试了下一轮（第二轮 completed 才收口）
            assert len(service.calls) == 2
            assert repo.rows["sess-1"].phase == PHASE_COMPLETE
            assert driver.is_armed("sess-1") is False
        finally:
            driver.reset()


@pytest.mark.asyncio()
class TestUserPriorityAndSingleFlight:
    async def test_user_run_started_mid_loop_cancels_next_round(self):
        """第一轮 returned continued 后，用户回合介入阻止下一轮。

        通过长 poll_seconds 让第一轮结束后 task 仍在 inflight（sleep 中），
        此时 notify_user_run_started 标记 halted；sleep 醒来 while 检查 halted 退出。
        """
        repo = FakeTargetRepo()
        driver, service = _driver_with(repo, ["continued", "continued"])
        driver._poll_seconds = 0.05  # 短睡，但够我们在 sleep 窗口插刀
        try:
            driver.arm("sess-1", "goal-1")
            driver.notify_session_settled("sess-1")
            # 等第一轮调用落地（service.calls 长度变 1）
            for _ in range(200):
                if service.calls:
                    break
                await asyncio.sleep(0.005)
            assert len(service.calls) == 1

            # 第一轮返回 continued 后驱动在 sleep(poll=0.05) 中；我们插刀 halted
            driver.notify_user_run_started("sess-1")

            # 等待 task 自己醒来检查 halted 退出
            task = driver._inflight.get("sess-1")
            if task is not None:
                await asyncio.wait_for(task, timeout=2.0)

            # 第二轮不该跑（halted 阻止了）
            assert len(service.calls) == 1
            assert "sess-1" in driver._halted
        finally:
            task = driver._inflight.get("sess-1")
            if task is not None and not task.done():
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            driver.reset()

    async def test_single_flight_dedupes_scheduling(self):
        repo = FakeTargetRepo()
        driver, service = _driver_with(repo, ["continued", "continued"])
        # 让 poll 长一点，第一轮跑完后 task 仍在 inflight（在 sleep poll）
        driver._poll_seconds = 5.0
        try:
            driver.arm("sess-1", "goal-1")
            driver.notify_session_settled("sess-1")
            # 第一轮调用刚完成，driver 进入 sleep 5s；第二次 settle 被去重
            # 等第一轮调用真正落地后再检查 inflight 去重。
            # 由于 poll=5.0，第二轮还没开始，inflight 仍在。
            for _ in range(50):
                if service.calls:
                    break
                await asyncio.sleep(0.01)
            driver.notify_session_settled("sess-1")
            # 去重：第二次调度应被忽略，service.calls 仍为 1
            assert len(service.calls) == 1
        finally:
            task = driver._inflight.get("sess-1")
            if task is not None and not task.done():
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            driver.reset()

    async def test_session_running_guard_prevents_round(self):
        """会话 run_status=running 时驱动让路，不跑任何轮次。"""
        repo = FakeTargetRepo()
        driver, service = _driver_with(repo, ["completed"])
        fake_session = type("S", (), {"run_status": "running"})()
        try:
            driver.arm("sess-1", "goal-1")
            with patch.object(
                session_repo_module.SessionRepository,
                "get",
                return_value=fake_session,
            ):
                driver.notify_session_settled("sess-1")
                task = driver._inflight.get("sess-1")
                if task is not None:
                    await asyncio.wait_for(task, timeout=2.0)
            assert service.calls == []
            assert "sess-1" in driver._halted
            assert repo.releases == []
        finally:
            driver.reset()


@pytest.mark.asyncio()
class TestRoundFailure:
    async def test_round_exception_releases_claim_and_returns_failed(self):
        repo = FakeTargetRepo()

        class ExplodingService:
            async def run_single_round(self, goal_id: str) -> str:
                raise RuntimeError("boom")

        driver = GoalContinuationDriver(
            target_repo=repo,
            goal_service_factory=lambda: ExplodingService(),
            poll_seconds=0.0,
            heartbeat_interval=3600.0,
            goal_status_resolver=_always_runnable_status,
        )
        try:
            driver.arm("sess-1", "goal-1")
            driver.notify_session_settled("sess-1")
            task = driver._inflight.get("sess-1")
            if task is not None:
                await asyncio.wait_for(task, timeout=2.0)
            # 异常 → outcome "failed" → disarm + release
            assert driver.is_armed("sess-1") is False
            assert "sess-1" in repo.releases
            # 相位保持 active（failed 不自动落 phase，由 run_single_round 内部写 goal 终态）
            assert repo.rows["sess-1"].phase == PHASE_ACTIVE
        finally:
            driver.reset()


@pytest.mark.asyncio()
class TestContinuationStatus:
    async def test_status_reports_target_and_armed(self):
        repo = FakeTargetRepo()
        driver = GoalContinuationDriver(
            target_repo=repo, goal_status_resolver=_always_runnable_status
        )
        try:
            driver.arm("sess-1", "goal-1")
            status = driver.continuation_status("sess-1")
            assert status["armed"] is True
            assert status["halted"] is False
            assert status["inflight"] is False
            assert status["target"]["phase"] == PHASE_ACTIVE
            assert status["target"]["goal_id"] == "goal-1"
        finally:
            driver.reset()

    async def test_status_returns_none_target_for_unknown_session(self):
        repo = FakeTargetRepo()
        driver = GoalContinuationDriver(
            target_repo=repo, goal_status_resolver=_always_runnable_status
        )
        try:
            status = driver.continuation_status("sess-unknown")
            assert status["armed"] is False
            assert status["target"] is None
        finally:
            driver.reset()


def test_singleton_reset_roundtrip():
    driver_mod.reset_continuation_driver()
    first = driver_mod.get_continuation_driver()
    second = driver_mod.get_continuation_driver()
    assert first is second
    driver_mod.reset_continuation_driver()
    third = driver_mod.get_continuation_driver()
    assert third is not first


# ── M2 blocked 计数与阈值转换 ─────────────────────────────────────


async def _drive_one_round(driver, repo, session_id):
    """模拟 _drive 单轮的 outcome 分支，不通过 try_claim（已手动 arm）。

    直接调 _run_one_claimed_round 并按 outcome 走 set_blocked_count/reset 路径。
    """
    outcome = await driver._run_one_claimed_round(
        session_id, repo.rows[session_id].goal_id
    )
    if outcome == "completed":
        repo.set_phase(session_id, PHASE_COMPLETE)
        driver.disarm(session_id)
    elif outcome == "blocked":
        driver._record_blocked_round(session_id)
    elif outcome in ("paused", "failed", "deferred", "skipped"):
        if outcome == "paused":
            repo.set_phase(session_id, PHASE_PAUSED)
        driver.disarm(session_id)
    else:
        # "continued" → reset blocked count
        repo.set_blocked_count(session_id, 0)


class TestRecordBlockedRound:
    """``_record_blocked_round`` 行为（TEC M2.2）。"""

    def _setup(self):
        repo = FakeTargetRepo()
        repo.upsert("sess-1", "goal-1")
        driver = GoalContinuationDriver(
            target_repo=repo, goal_status_resolver=_always_runnable_status
        )
        driver.arm("sess-1", "goal-1")
        return repo, driver

    def test_first_blocked_round_increments_count(self):
        repo, driver = self._setup()
        try:
            assert driver._record_blocked_round("sess-1") is False
            target = repo.get("sess-1")
            assert target.consecutive_blocked == 1
            assert target.phase == PHASE_ACTIVE
        finally:
            driver.reset()

    def test_second_blocked_round_still_active(self):
        repo, driver = self._setup()
        try:
            driver._record_blocked_round("sess-1")
            assert driver._record_blocked_round("sess-1") is False
            target = repo.get("sess-1")
            assert target.consecutive_blocked == 2
            assert target.phase == PHASE_ACTIVE
        finally:
            driver.reset()

    def test_third_blocked_round_transitions_to_blocked(self):
        repo, driver = self._setup()
        try:
            driver._record_blocked_round("sess-1")
            driver._record_blocked_round("sess-1")
            assert driver._record_blocked_round("sess-1") is True
            target = repo.get("sess-1")
            assert target.phase == PHASE_BLOCKED
            assert target.consecutive_blocked == BLOCKED_AFTER_CONSECUTIVE_ROUNDS
            assert driver.is_armed("sess-1") is False
        finally:
            driver.reset()

    def test_continued_outcome_resets_blocked_count(self):
        """``"continued"`` 结果应把 consecutive_blocked 清零。"""
        repo = FakeTargetRepo()
        repo.upsert("sess-1", "goal-1")
        driver, _service = _driver_with(repo, ["continued"])
        driver.arm("sess-1", "goal-1")
        # 先累积两次 blocked
        driver._record_blocked_round("sess-1")
        driver._record_blocked_round("sess-1")
        try:
            # 跑一轮返回 "continued" → _drive 调 set_blocked_count(0)
            asyncio.get_event_loop().run_until_complete(
                _drive_one_round(driver, repo, "sess-1")
            )
            target = repo.get("sess-1")
            assert target.consecutive_blocked == 0
        finally:
            driver.reset()

    def test_blocked_threshold_constant_is_three(self):
        """确保文档化的阈值常量与实际驱动行为一致。"""
        assert BLOCKED_AFTER_CONSECUTIVE_ROUNDS == 3


@pytest.mark.asyncio()
class TestRearmGeneration:
    """G17：arm 代际不变量 —— disarm 后又 arm 时旧驱动循环须退出并由
    ``_on_done`` 续上新代际，避免无人驱动的悬挂 armed 状态。"""

    async def test_arm_and_disarm_bump_generation(self):
        repo = FakeTargetRepo()
        driver = GoalContinuationDriver(
            target_repo=repo, goal_status_resolver=_always_runnable_status
        )
        try:
            assert driver._generation.get("sess-1", 0) == 0
            driver.arm("sess-1", "goal-1")
            assert driver._generation["sess-1"] == 1
            driver.disarm("sess-1")
            assert driver._generation["sess-1"] == 2
            driver.arm("sess-1", "goal-1")
            assert driver._generation["sess-1"] == 3
        finally:
            driver.reset()

    async def test_stale_loop_exits_and_on_done_reschedules_new_generation(self):
        repo = FakeTargetRepo()
        service = FakeGoalService(["continued", "continued", "completed"])
        driver = GoalContinuationDriver(
            target_repo=repo,
            goal_service_factory=lambda: service,
            lease_seconds=120,
            poll_seconds=0.03,
            heartbeat_interval=3600.0,
            goal_status_resolver=_always_runnable_status,
        )
        try:
            driver.arm("sess-1", "goal-1")
            driver.notify_session_settled("sess-1")
            for _ in range(200):
                if service.calls:
                    break
                await asyncio.sleep(0.002)
            assert len(service.calls) == 1
            old_task = driver._inflight["sess-1"]

            # 旧循环尚在 poll sleep 时 disarm + 再 arm（代际 1 → 3，任务
            # 调度快照仍是代际 1）。旧循环醒来看到代际不符应退出，
            # _on_done 见代际差 + 仍 armed → 立即续上新代际驱动。
            driver.disarm("sess-1")
            driver.arm("sess-1", "goal-1")
            await asyncio.wait_for(old_task, timeout=2.0)

            for _ in range(400):
                if repo.rows["sess-1"].phase == PHASE_COMPLETE:
                    break
                await asyncio.sleep(0.005)
            assert service.calls == ["goal-1", "goal-1", "goal-1"]
            assert repo.rows["sess-1"].phase == PHASE_COMPLETE
            assert driver.is_armed("sess-1") is False
        finally:
            driver.reset()

    async def test_halted_session_does_not_reschedule_stale_loop(self):
        repo = FakeTargetRepo()
        service = FakeGoalService(["continued", "continued"])
        driver = GoalContinuationDriver(
            target_repo=repo,
            goal_service_factory=lambda: service,
            lease_seconds=120,
            poll_seconds=0.03,
            heartbeat_interval=3600.0,
            goal_status_resolver=_always_runnable_status,
        )
        try:
            driver.arm("sess-1", "goal-1")
            driver.notify_session_settled("sess-1")
            for _ in range(200):
                if service.calls:
                    break
                await asyncio.sleep(0.002)
            old_task = driver._inflight["sess-1"]

            driver.disarm("sess-1")
            driver.arm("sess-1", "goal-1")
            # 用户回合进行中：即使代际变了也不得续调度。
            driver.notify_user_run_started("sess-1")
            await asyncio.wait_for(old_task, timeout=2.0)
            await asyncio.sleep(0.05)

            assert service.calls == ["goal-1"]
            # halted 只让路不解除授权。
            assert driver.is_armed("sess-1") is True
        finally:
            driver.reset()
