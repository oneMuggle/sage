"""批次 2D G9：显式 WAITING 相位单元测试。

对标 hermes ``WAIT barrier``：目标可显式进入等待态，屏障目标
``wait_on ∈ job / session / pid / seconds / delegation``；等待不消耗轮
预算，事件到达（作业终态 / 会话空闲 / 进程退出 / 计时到期）或硬过期
后唤醒。等待必须有真实载体——除 ``seconds`` 外，其余 kind 在没有任何
在飞作业/进程时拒绝进入。

覆盖：
- ``enter_wait`` 校验（非法 kind / 缺失字段 / 作业终态 / 无活跃作业 /
  pid 已死 / seconds 越界）；
- ``enter_wait`` 成功：状态 WAITING、wait_on 落库、释放认领；
- ``_wait_barrier_met`` 全分支 + 硬过期 fail-open + 注册表异常 fail-open；
- ``resolve_wait``：WAITING → PENDING、清空 wait_on；
- ``run_single_round``：屏障未满足返回 "waiting"；满足后正常执行一轮；
- 仓储 ``reset_waiting_to_paused``：重启恢复为 PAUSED(restart)。
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from backend.data.goal_repository import GoalRepository
from backend.domain.autonomous_goals import (
    ExecutionRound,
    Goal,
    GoalStatus,
)
from backend.domain.job import JobStatus
from backend.services.checkpoint_manager import CheckpointReport
from backend.services.goal_service import (
    MAX_BARRIER_WAIT_SECONDS,
    GoalService,
)
from backend.utils.timezones import utc_now

pytestmark = pytest.mark.unit


class _FakeCheckpoints:
    async def verify_all(self, checkpoints: Any) -> CheckpointReport:
        return CheckpointReport(
            total=0,
            passed=0,
            failed=0,
            pending=0,
            results=[],
            progress_percentage=0.0,
        )


class _FakeWindow:
    def should_execute_now(self, goal: Any) -> bool:
        return True

    def get_next_execution_time(self, goal: Any) -> Any:
        return utc_now()


class _StubRoundService(GoalService):
    """把执行轮打桩为"有工具动作、正常结束"的轮次。"""

    async def execute_round(self, goal_id: str) -> ExecutionRound:  # noqa: D401
        now = utc_now()
        return ExecutionRound(
            round_number=1,
            started_at=now,
            completed_at=now,
            tasks_executed=1,
            tasks_succeeded=1,
        )


class _FakeJobs:
    """JobRegistry 最小桩：``status_of`` + ``list_jobs(owner=)``。"""

    def __init__(self) -> None:
        self._jobs: dict = {}

    def add(
        self,
        job_id: str,
        status: JobStatus,
        owner: str = "sess-1",
    ) -> None:
        self._jobs[job_id] = SimpleNamespace(
            job_id=job_id,
            status=status,
            owner_session_id=owner,
        )

    def status_of(self, job_id: str) -> Optional[SimpleNamespace]:
        return self._jobs.get(job_id)

    def list_jobs(self, owner: Optional[str] = None) -> list:
        return [
            snap
            for snap in self._jobs.values()
            if owner is None or snap.owner_session_id == owner
        ]


class _BoomJobs:
    """任何查询都抛错的注册表桩（屏障必须 fail-open）。"""

    def status_of(self, job_id: str) -> Any:  # noqa: ARG002
        raise RuntimeError("registry down")

    def list_jobs(self, owner: Optional[str] = None) -> list:  # noqa: ARG002
        raise RuntimeError("registry down")


def _service(jobs: Any = None) -> GoalService:
    return _StubRoundService(
        goal_repository=GoalRepository(),
        checkpoint_manager=_FakeCheckpoints(),
        time_window_manager=_FakeWindow(),
        job_registry=jobs,
    )


def _waiting_goal(kind: str, seconds_ago: float = 0.0, **extra: Any) -> Goal:
    wait_on = {
        "kind": kind,
        **extra,
        "since": (utc_now() - timedelta(seconds=seconds_ago)).isoformat(),
    }
    return Goal(
        id="goal-wait",
        name="n",
        description="d",
        status=GoalStatus.WAITING,
        wait_on=wait_on,
    )


# ─── enter_wait 校验 ─────────────────────────────────────────────────


class TestEnterWaitValidation:
    @pytest.mark.asyncio()
    async def test_unknown_kind_rejected(self, setup_test_db) -> None:
        svc = _service(_FakeJobs())
        goal = await svc.create_goal("w", "d")

        with pytest.raises(ValueError, match="未知的等待类型"):
            await svc.enter_wait(goal.id, {"kind": "bogus"})

    @pytest.mark.asyncio()
    async def test_job_kind_requires_live_job(self, setup_test_db) -> None:
        jobs = _FakeJobs()
        svc = _service(jobs)
        goal = await svc.create_goal("w", "d")

        with pytest.raises(ValueError, match="必须提供 job_id"):  # 缺 job_id
            await svc.enter_wait(goal.id, {"kind": "job"})
        with pytest.raises(ValueError, match="后台作业不存在"):  # 作业不存在
            await svc.enter_wait(goal.id, {"kind": "job", "job_id": "nope"})

        jobs.add("done-job", JobStatus.COMPLETED)
        with pytest.raises(ValueError, match="已终态"):  # 作业已终态
            await svc.enter_wait(goal.id, {"kind": "job", "job_id": "done-job"})

    @pytest.mark.asyncio()
    async def test_session_kind_requires_live_jobs(self, setup_test_db) -> None:
        jobs = _FakeJobs()
        jobs.add("old", JobStatus.FAILED, owner="sess-x")
        svc = _service(jobs)
        goal = await svc.create_goal("w", "d")

        with pytest.raises(ValueError, match="必须提供 session_id"):  # 缺 session_id
            await svc.enter_wait(goal.id, {"kind": "session"})
        with pytest.raises(
            ValueError, match="没有运行中的后台作业"
        ):  # 会话无活跃作业
            await svc.enter_wait(
                goal.id, {"kind": "session", "session_id": "sess-x"}
            )

    @pytest.mark.asyncio()
    async def test_delegation_kind_requires_live_jobs(
        self, setup_test_db
    ) -> None:
        jobs = _FakeJobs()
        svc = _service(jobs)
        goal = await svc.create_goal("w", "d")

        with pytest.raises(
            ValueError, match="没有运行中的后台作业"
        ):  # 无活跃委派
            await svc.enter_wait(
                goal.id, {"kind": "delegation", "session_id": "sess-1"}
            )

    @pytest.mark.asyncio()
    async def test_pid_kind_requires_live_process(
        self, setup_test_db, monkeypatch
    ) -> None:
        svc = _service(_FakeJobs())
        goal = await svc.create_goal("w", "d")
        monkeypatch.setattr(
            GoalService, "_pid_alive", staticmethod(lambda pid: False)
        )

        with pytest.raises(ValueError, match="必须提供有效 pid"):  # 缺 pid
            await svc.enter_wait(goal.id, {"kind": "pid"})
        with pytest.raises(
            ValueError, match="进程不存在或不可观测"
        ):  # 进程不在
            await svc.enter_wait(goal.id, {"kind": "pid", "pid": 999999})

    @pytest.mark.asyncio()
    async def test_seconds_kind_bounds(self, setup_test_db) -> None:
        svc = _service(_FakeJobs())
        goal = await svc.create_goal("w", "d")

        with pytest.raises(ValueError, match="必须提供 seconds"):  # 缺 seconds
            await svc.enter_wait(goal.id, {"kind": "seconds"})
        with pytest.raises(ValueError, match="等待时长必须在"):  # 非正
            await svc.enter_wait(goal.id, {"kind": "seconds", "seconds": 0})
        with pytest.raises(ValueError, match="等待时长必须在"):  # 超上限
            await svc.enter_wait(
                goal.id,
                {
                    "kind": "seconds",
                    "seconds": MAX_BARRIER_WAIT_SECONDS + 1,
                },
            )


# ─── enter_wait 成功路径 ─────────────────────────────────────────────


class TestEnterWaitSuccess:
    @pytest.mark.asyncio()
    async def test_enters_waiting_and_persists(self, setup_test_db) -> None:
        jobs = _FakeJobs()
        jobs.add("j1", JobStatus.RUNNING)
        svc = _service(jobs)
        goal = await svc.create_goal("w", "d")

        updated = await svc.enter_wait(
            goal.id, {"kind": "job", "job_id": "j1"}, reason="等子代理"
        )

        assert updated.status is GoalStatus.WAITING
        reloaded = svc.goal_repo.get(goal.id)
        assert reloaded is not None
        assert reloaded.status is GoalStatus.WAITING
        assert reloaded.wait_on is not None
        assert reloaded.wait_on["kind"] == "job"
        assert reloaded.wait_on["job_id"] == "j1"
        assert "since" in reloaded.wait_on

    @pytest.mark.asyncio()
    async def test_enter_wait_releases_claim(self, setup_test_db) -> None:
        jobs = _FakeJobs()
        jobs.add("j1", JobStatus.RUNNING)
        svc = _service(jobs)
        goal = await svc.create_goal("w", "d")
        assert svc.goal_repo.try_claim(goal.id) is not None

        await svc.enter_wait(goal.id, {"kind": "job", "job_id": "j1"})

        # claim 已释放：再次认领应成功
        assert svc.goal_repo.try_claim(goal.id) is not None

    @pytest.mark.asyncio()
    async def test_seconds_always_allowed(self, setup_test_db) -> None:
        svc = _service(_FakeJobs())
        goal = await svc.create_goal("w", "d")

        updated = await svc.enter_wait(
            goal.id, {"kind": "seconds", "seconds": 60}
        )

        assert updated.status is GoalStatus.WAITING

    @pytest.mark.asyncio()
    async def test_pid_alive_allowed(self, setup_test_db, monkeypatch) -> None:
        svc = _service(_FakeJobs())
        goal = await svc.create_goal("w", "d")
        monkeypatch.setattr(
            GoalService, "_pid_alive", staticmethod(lambda pid: True)
        )

        updated = await svc.enter_wait(goal.id, {"kind": "pid", "pid": 1234})

        assert updated.status is GoalStatus.WAITING


# ─── 屏障判定 ────────────────────────────────────────────────────────


class TestWaitBarrierMet:
    def test_seconds_not_elapsed(self) -> None:
        svc = _service()
        goal = _waiting_goal("seconds", seconds=3600)
        assert svc._wait_barrier_met(goal) is False

    def test_seconds_elapsed(self) -> None:
        svc = _service()
        goal = _waiting_goal("seconds", seconds_ago=61, seconds=60)
        assert svc._wait_barrier_met(goal) is True

    def test_hard_expiry_fails_open(self) -> None:
        svc = _service()
        goal = _waiting_goal(
            "seconds",
            seconds_ago=MAX_BARRIER_WAIT_SECONDS + 5,
            seconds=MAX_BARRIER_WAIT_SECONDS,
        )
        assert svc._wait_barrier_met(goal) is True

    def test_job_running_keeps_waiting(self) -> None:
        jobs = _FakeJobs()
        jobs.add("j1", JobStatus.RUNNING)
        svc = _service(jobs)
        assert svc._wait_barrier_met(_waiting_goal("job", job_id="j1")) is False

    def test_job_terminal_or_vanished_resolves(self) -> None:
        jobs = _FakeJobs()
        jobs.add("done", JobStatus.COMPLETED)
        svc = _service(jobs)
        assert svc._wait_barrier_met(_waiting_goal("job", job_id="done")) is True
        assert (
            svc._wait_barrier_met(_waiting_goal("job", job_id="vanished"))
            is True
        )

    def test_session_with_live_job_keeps_waiting(self) -> None:
        jobs = _FakeJobs()
        jobs.add("j1", JobStatus.PENDING, owner="sess-1")
        svc = _service(jobs)
        assert (
            svc._wait_barrier_met(
                _waiting_goal("session", session_id="sess-1")
            )
            is False
        )

    def test_session_idle_resolves(self) -> None:
        jobs = _FakeJobs()
        jobs.add("j1", JobStatus.KILLED, owner="sess-1")
        svc = _service(jobs)
        assert (
            svc._wait_barrier_met(
                _waiting_goal("delegation", session_id="sess-1")
            )
            is True
        )

    def test_pid_barrier(self, monkeypatch) -> None:
        svc = _service()
        goal = _waiting_goal("pid", pid=4321)
        monkeypatch.setattr(
            GoalService, "_pid_alive", staticmethod(lambda pid: True)
        )
        assert svc._wait_barrier_met(goal) is False
        monkeypatch.setattr(
            GoalService, "_pid_alive", staticmethod(lambda pid: False)
        )
        assert svc._wait_barrier_met(goal) is True

    def test_no_registry_fails_open(self) -> None:
        svc = _service(None)
        assert (
            svc._wait_barrier_met(_waiting_goal("job", job_id="whatever"))
            is True
        )

    def test_registry_error_fails_open(self) -> None:
        svc = _service(_BoomJobs())
        assert svc._wait_barrier_met(_waiting_goal("job", job_id="j1")) is True


# ─── resolve_wait ────────────────────────────────────────────────────


class TestResolveWait:
    @pytest.mark.asyncio()
    async def test_resolves_to_pending_and_clears(self, setup_test_db) -> None:
        svc = _service(_FakeJobs())
        goal = await svc.create_goal("w", "d")
        await svc.enter_wait(goal.id, {"kind": "seconds", "seconds": 60})

        resolved = await svc.resolve_wait(goal.id, reason="job done")

        assert resolved is not None
        assert resolved.status is GoalStatus.PENDING
        reloaded = svc.goal_repo.get(goal.id)
        assert reloaded is not None
        assert reloaded.status is GoalStatus.PENDING
        assert reloaded.wait_on is None

    @pytest.mark.asyncio()
    async def test_resolve_non_waiting_is_noop(self, setup_test_db) -> None:
        svc = _service(_FakeJobs())
        goal = await svc.create_goal("w", "d")

        resolved = await svc.resolve_wait(goal.id)

        assert resolved is not None
        assert resolved.status is GoalStatus.PENDING


# ─── run_single_round 接线 ───────────────────────────────────────────


class TestSingleRoundWaiting:
    @pytest.mark.asyncio()
    async def test_unmet_barrier_returns_waiting(self, setup_test_db) -> None:
        svc = _service(_FakeJobs())
        goal = await svc.create_goal("w", "d")
        await svc.enter_wait(goal.id, {"kind": "seconds", "seconds": 600})

        outcome = await svc.run_single_round(goal.id)

        assert outcome == "waiting"
        reloaded = svc.goal_repo.get(goal.id)
        assert reloaded is not None
        assert reloaded.status is GoalStatus.WAITING

    @pytest.mark.asyncio()
    async def test_met_barrier_resolves_and_executes(
        self, setup_test_db
    ) -> None:
        jobs = _FakeJobs()
        jobs.add("j1", JobStatus.RUNNING)
        svc = _service(jobs)
        goal = await svc.create_goal("w", "d")
        await svc.enter_wait(goal.id, {"kind": "job", "job_id": "j1"})

        # 等待期间作业完成 → 屏障满足，下一轮驱动应唤醒并正常执行一轮。
        jobs.add("j1", JobStatus.COMPLETED)

        outcome = await svc.run_single_round(goal.id)

        assert outcome == "continued"
        reloaded = svc.goal_repo.get(goal.id)
        assert reloaded is not None
        assert reloaded.status is GoalStatus.PAUSED
        assert reloaded.wait_on is None
        assert reloaded.rounds


# ─── 重启恢复 ────────────────────────────────────────────────────────


class TestResetWaitingOnRestart:
    @pytest.mark.asyncio()
    async def test_reset_waiting_to_paused(self, setup_test_db) -> None:
        svc = _service(_FakeJobs())
        goal = await svc.create_goal("w", "d")
        await svc.enter_wait(goal.id, {"kind": "seconds", "seconds": 60})

        changed = svc.goal_repo.reset_waiting_to_paused()

        assert changed >= 1
        reloaded = svc.goal_repo.get(goal.id)
        assert reloaded is not None
        assert reloaded.status is GoalStatus.PAUSED
        assert reloaded.wait_on is None
        assert reloaded.status_reason is not None
        assert reloaded.status_reason["code"] == "restart"
