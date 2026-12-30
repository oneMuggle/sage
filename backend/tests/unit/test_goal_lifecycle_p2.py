"""Goal 生命周期 P2 单元测试：G16 自动等待与续期 / G18 阻塞归并。

（G15 收尾回合的测试见 ``test_goal_wrapup.py``。）

覆盖：
- G16：``_maybe_auto_wait``（waiting / none / discarded 三分支）、
  ``_wait_target_active``（job / session / delegation / pid / 异常）、
  ``_renew_wait_if_active``（活跃续期 / 最小间隔 / seconds 不续期 / 不活跃）、
  ``run_single_round``：无进展 + 活跃作业 → "waiting"（无作业 → "blocked"）；
- G18：``_block_repeat_count`` 全分支、``_apply_auto_block`` repeat 写入
  JSON（同因递增 / 异因归 1 / CAS 冲突丢弃）、``push_goal_notification``
  重复阻塞标题与 payload.repeat。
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
    GoalReasonCode,
    GoalStatus,
)
from backend.domain.job import JobStatus
from backend.services.checkpoint_manager import CheckpointReport
from backend.services.goal_service import (
    AUTO_WAIT_REASON,
    GoalService,
)
from backend.services.notification_outbox import (
    drain_outbox,
    push_goal_notification,
)
from backend.utils.timezones import utc_now

pytestmark = pytest.mark.unit


# ─── 夹具（仿 test_goal_wait 的桩）─────────────────────────────────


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
    async def execute_round(self, goal_id: str) -> ExecutionRound:  # noqa: D401
        now = utc_now()
        return ExecutionRound(
            round_number=1,
            started_at=now,
            completed_at=now,
            tasks_executed=1,
            tasks_succeeded=1,
        )


class _NoProgressRoundService(GoalService):
    """无进展轮桩：有工具动作但零成功任务 + 检查点完成度不动。"""

    async def execute_round(self, goal_id: str) -> ExecutionRound:  # noqa: D401
        now = utc_now()
        return ExecutionRound(
            round_number=1,
            started_at=now,
            completed_at=now,
            tasks_executed=1,
            tasks_succeeded=0,
        )


class _FakeJobs:
    # 最小 JobRegistry 桩：status_of + list_jobs(owner=)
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
    def status_of(self, job_id: str) -> Any:  # noqa: ARG002
        raise RuntimeError("registry down")

    def list_jobs(self, owner: Optional[str] = None) -> list:  # noqa: ARG002
        raise RuntimeError("registry down")


def _service(
    jobs: Any = None,
    *,
    service_cls: type = _StubRoundService,
) -> GoalService:
    return service_cls(
        goal_repository=GoalRepository(),
        checkpoint_manager=_FakeCheckpoints(),
        time_window_manager=_FakeWindow(),
        job_registry=jobs,
    )


def _report(total: int = 2, passed: int = 2, pct: float = 100.0) -> CheckpointReport:
    return CheckpointReport(
        total=total,
        passed=passed,
        failed=total - passed,
        pending=0,
        results=[],
        progress_percentage=pct,
    )


# ─── G16：_maybe_auto_wait ──────────────────────────────────────────


class TestMaybeAutoWait:
    @pytest.mark.asyncio()
    async def test_returns_none_without_registry_or_session_or_jobs(
        self, setup_test_db
    ):
        svc_no_jobs = _service(None)
        goal = await svc_no_jobs.create_goal("w", "d", session_id="sess-1")
        assert svc_no_jobs._maybe_auto_wait(goal) == "none"

        jobs = _FakeJobs()
        jobs.add("j1", JobStatus.RUNNING, owner="sess-1")
        svc = _service(jobs)
        no_session = await svc.create_goal("w2", "d")
        assert svc._maybe_auto_wait(no_session) == "none"
        idle_session = await svc.create_goal("w3", "d", session_id="sess-2")
        assert svc._maybe_auto_wait(idle_session) == "none"

        # 终态作业不算活跃
        jobs_dead = _FakeJobs()
        jobs_dead.add("old", JobStatus.COMPLETED, owner="sess-3")
        svc_dead = _service(jobs_dead)
        dead_session = await svc_dead.create_goal("w4", "d", session_id="sess-3")
        assert svc_dead._maybe_auto_wait(dead_session) == "none"

    @pytest.mark.asyncio()
    async def test_live_jobs_enters_waiting_and_persists(self, setup_test_db):
        jobs = _FakeJobs()
        jobs.add("j1", JobStatus.RUNNING, owner="sess-1")
        svc = _service(jobs)
        goal = await svc.create_goal("w", "d", session_id="sess-1")

        assert svc._maybe_auto_wait(goal) == "waiting"
        reloaded = GoalRepository().get(goal.id)
        assert reloaded.status is GoalStatus.WAITING
        assert reloaded.wait_on["kind"] == "session"
        assert reloaded.wait_on["session_id"] == "sess-1"
        assert reloaded.wait_on.get("since")
        assert reloaded.status_reason == {
            "code": GoalReasonCode.WAIT,
            "detail": AUTO_WAIT_REASON,
        }

    @pytest.mark.asyncio()
    async def test_cas_conflict_discards(self, setup_test_db):
        jobs = _FakeJobs()
        jobs.add("j1", JobStatus.RUNNING, owner="sess-1")
        svc = _service(jobs)
        goal = await svc.create_goal("w", "d", session_id="sess-1")

        outcome = svc._maybe_auto_wait(
            goal, expected_revision=int(goal.revision) + 99
        )
        assert outcome == "discarded"
        reloaded = GoalRepository().get(goal.id)
        assert reloaded.status is GoalStatus.PENDING
        assert reloaded.wait_on is None


# ─── G16：_wait_target_active ───────────────────────────────────────


class TestWaitTargetActive:
    def test_kind_branches(self):
        jobs = _FakeJobs()
        jobs.add("live", JobStatus.RUNNING, owner="sess-1")
        jobs.add("dead", JobStatus.COMPLETED, owner="sess-2")
        jobs.add("deleg", JobStatus.PENDING, owner="sess-3")
        svc = _service(jobs)

        assert svc._wait_target_active({"kind": "job", "job_id": "live"}) is True
        assert svc._wait_target_active({"kind": "job", "job_id": "dead"}) is False
        assert svc._wait_target_active({"kind": "job", "job_id": "missing"}) is False
        assert svc._wait_target_active({"kind": "job"}) is False
        assert (
            svc._wait_target_active({"kind": "session", "session_id": "sess-1"})
            is True
        )
        assert (
            svc._wait_target_active({"kind": "session", "session_id": "sess-2"})
            is False
        )
        assert (
            svc._wait_target_active({"kind": "delegation", "session_id": "sess-3"})
            is True
        )
        assert svc._wait_target_active({"kind": "session"}) is False
        assert svc._wait_target_active({"kind": "seconds", "seconds": 10}) is False
        assert svc._wait_target_active({"kind": "bogus"}) is False
        assert svc._wait_target_active({}) is False

    def test_registry_none_and_boom_are_inactive(self):
        svc_none = _service(None)
        assert svc_none._wait_target_active({"kind": "job", "job_id": "x"}) is False
        assert (
            svc_none._wait_target_active({"kind": "session", "session_id": "s"})
            is False
        )
        svc_boom = _service(_BoomJobs())
        assert svc_boom._wait_target_active({"kind": "job", "job_id": "x"}) is False
        assert (
            svc_boom._wait_target_active({"kind": "session", "session_id": "s"})
            is False
        )

    def test_pid_branch(self, monkeypatch):
        svc = _service(None)
        monkeypatch.setattr(
            GoalService,
            "_pid_alive",
            staticmethod(lambda pid: pid == 4242),
        )
        assert svc._wait_target_active({"kind": "pid", "pid": 4242}) is True
        assert svc._wait_target_active({"kind": "pid", "pid": 1}) is False
        assert svc._wait_target_active({"kind": "pid", "pid": "bad"}) is False
        assert svc._wait_target_active({"kind": "pid"}) is False


# ─── G16：_renew_wait_if_active ─────────────────────────────────────


class TestRenewWaitIfActive:
    @staticmethod
    async def _wait_goal(svc: GoalService, kind: str, seconds_ago: float, **extra: Any) -> Goal:
        session_id = extra.pop("session_id", "sess-1")
        goal = await svc.create_goal("w", "d", session_id=session_id)
        wait_on = {"kind": kind, **extra}
        if kind in ("session", "delegation"):
            wait_on["session_id"] = session_id
        goal.status = GoalStatus.WAITING
        goal.wait_on = {
            **wait_on,
            "since": (utc_now() - timedelta(seconds=seconds_ago)).isoformat(),
        }
        svc.goal_repo.update(goal)
        return goal

    @pytest.mark.asyncio()
    async def test_active_session_renews_since(self, setup_test_db):
        jobs = _FakeJobs()
        jobs.add("j1", JobStatus.RUNNING, owner="sess-1")
        svc = _service(jobs)
        goal = await self._wait_goal(svc, "session", 120.0, session_id="sess-1")
        old_since = goal.wait_on["since"]

        assert svc._renew_wait_if_active(goal) is True
        assert goal.wait_on["since"] > old_since
        reloaded = GoalRepository().get(goal.id)
        assert reloaded.wait_on["since"] == goal.wait_on["since"]

    @pytest.mark.asyncio()
    async def test_recent_renew_is_throttled(self, setup_test_db):
        jobs = _FakeJobs()
        jobs.add("j1", JobStatus.RUNNING, owner="sess-1")
        svc = _service(jobs)
        goal = await self._wait_goal(svc, "session", 5.0, session_id="sess-1")
        old_since = goal.wait_on["since"]

        assert svc._renew_wait_if_active(goal) is False
        assert goal.wait_on["since"] == old_since

    @pytest.mark.asyncio()
    async def test_inactive_target_not_renewed(self, setup_test_db):
        jobs = _FakeJobs()
        jobs.add("done", JobStatus.COMPLETED, owner="sess-1")
        svc = _service(jobs)
        goal = await self._wait_goal(svc, "session", 120.0, session_id="sess-1")
        old_since = goal.wait_on["since"]

        assert svc._renew_wait_if_active(goal) is False
        assert goal.wait_on["since"] == old_since

    @pytest.mark.asyncio()
    async def test_seconds_kind_never_renews(self, setup_test_db):
        svc = _service(_FakeJobs())
        goal = await self._wait_goal(svc, "seconds", 120.0, seconds=30)
        old_since = goal.wait_on["since"]

        assert svc._renew_wait_if_active(goal) is False
        assert goal.wait_on["since"] == old_since

    @pytest.mark.asyncio()
    async def test_missing_or_bad_since_not_renewed(self, setup_test_db):
        jobs = _FakeJobs()
        jobs.add("live", JobStatus.RUNNING, owner="sess-1")
        svc = _service(jobs)

        goal = await svc.create_goal("w", "d", session_id="sess-1")
        goal.wait_on = None
        assert svc._renew_wait_if_active(goal) is False

        goal.wait_on = {"kind": "job", "job_id": "live"}
        assert svc._renew_wait_if_active(goal) is False

        goal.wait_on = {"kind": "job", "job_id": "live", "since": "not-a-time"}
        assert svc._renew_wait_if_active(goal) is False

    @pytest.mark.asyncio()
    async def test_live_job_kind_renews(self, setup_test_db):
        jobs = _FakeJobs()
        jobs.add("live", JobStatus.RUNNING, owner="sess-1")
        svc = _service(jobs)
        goal = await self._wait_goal(svc, "job", 120.0, job_id="live")
        old_since = goal.wait_on["since"]

        assert svc._renew_wait_if_active(goal) is True
        assert goal.wait_on["since"] > old_since


# ─── G16：run_single_round 端到端 ───────────────────────────────────


class TestSingleRoundAutoWait:
    @pytest.mark.asyncio()
    async def test_no_progress_with_live_jobs_returns_waiting(self, setup_test_db):
        jobs = _FakeJobs()
        jobs.add("bg-1", JobStatus.RUNNING, owner="sess-1")
        svc = _service(jobs, service_cls=_NoProgressRoundService)
        goal = await svc.create_goal("w", "d", session_id="sess-1")

        outcome = await svc.run_single_round(goal.id)
        assert outcome == "waiting"
        reloaded = GoalRepository().get(goal.id)
        assert reloaded.status is GoalStatus.WAITING
        assert reloaded.wait_on["kind"] == "session"
        assert reloaded.wait_on["session_id"] == "sess-1"
        assert reloaded.status_reason["code"] == GoalReasonCode.WAIT
        assert reloaded.status_reason["detail"] == AUTO_WAIT_REASON

    @pytest.mark.asyncio()
    async def test_no_progress_without_live_jobs_still_blocks(self, setup_test_db):
        svc = _service(_FakeJobs(), service_cls=_NoProgressRoundService)
        goal = await svc.create_goal("w", "d", session_id="sess-1")

        outcome = await svc.run_single_round(goal.id)
        assert outcome == "blocked"
        reloaded = GoalRepository().get(goal.id)
        assert reloaded.status is GoalStatus.PAUSED
        assert reloaded.wait_on is None


# ─── G18：阻塞归并 ──────────────────────────────────────────────────


class TestBlockRepeatMerge:
    def test_repeat_count_branches(self):
        goal = Goal(id="g", name="n", description="d")
        assert GoalService._block_repeat_count(goal, "no-progress") == 1

        goal.block_reason = {"code": "no-progress", "detail": "x"}
        assert GoalService._block_repeat_count(goal, "no-progress") == 2

        goal.block_reason = {"code": "no-progress", "repeat": "2"}
        assert GoalService._block_repeat_count(goal, "no-progress") == 3

        goal.block_reason = {"code": "no-progress", "repeat": "bad"}
        assert GoalService._block_repeat_count(goal, "no-progress") == 2

        goal.block_reason = {"code": "gate-failed", "repeat": "2"}
        assert GoalService._block_repeat_count(goal, "no-progress") == 1

        goal.block_reason = "legacy-text"  # type: ignore[assignment]
        assert GoalService._block_repeat_count(goal, "no-progress") == 1

    @pytest.mark.asyncio()
    async def test_apply_auto_block_writes_repeat_json(self, setup_test_db):
        svc = _service(_FakeJobs())
        goal = await svc.create_goal("w", "d")

        assert svc._apply_auto_block(goal, GoalReasonCode.NO_PROGRESS, "第 1 次") is True
        first = GoalRepository().get(goal.id)
        assert first.status is GoalStatus.BLOCKED
        assert first.block_reason["code"] == "no-progress"
        assert first.block_reason["repeat"] == "1"
        assert first.status_reason == first.block_reason

        assert (
            svc._apply_auto_block(first, GoalReasonCode.NO_PROGRESS, "第 2 次") is True
        )
        second = GoalRepository().get(goal.id)
        assert second.block_reason["repeat"] == "2"
        assert second.status_reason["repeat"] == "2"

        assert (
            svc._apply_auto_block(second, GoalReasonCode.GATE_FAILED, "换原因") is True
        )
        third = GoalRepository().get(goal.id)
        assert third.block_reason["code"] == "gate-failed"
        assert third.block_reason["repeat"] == "1"

    @pytest.mark.asyncio()
    async def test_apply_auto_block_cas_conflict_discards(self, setup_test_db):
        svc = _service(_FakeJobs())
        goal = await svc.create_goal("w", "d")

        applied = svc._apply_auto_block(
            goal,
            GoalReasonCode.NO_PROGRESS,
            "冲突",
            expected_revision=int(goal.revision) + 99,
        )
        assert applied is False
        reloaded = GoalRepository().get(goal.id)
        assert reloaded.status is GoalStatus.PENDING
        assert reloaded.block_reason is None


class TestBlockedNotificationRepeat:
    def test_repeat_title_and_payload(self, setup_test_db):
        blocked = Goal(
            id="g-rep3", name="重复阻塞", description="d",
            status=GoalStatus.BLOCKED,
        )
        blocked.status_reason = {
            "code": "no-progress", "detail": "x", "repeat": "3",
        }
        blocked.last_error = "x"
        push_goal_notification(blocked)

        items = {
            item["goal_id"]: item for item in drain_outbox(kind="goal")
        }
        payload = items["g-rep3"]
        assert "同一原因第 3 次阻塞" in payload["title"]
        assert payload["repeat"] == 3
        assert payload["status"] == "blocked"

    def test_first_block_has_plain_title_and_repeat_one(self, setup_test_db):
        blocked = Goal(
            id="g-once", name="一次阻塞", description="d",
            status=GoalStatus.BLOCKED,
        )
        blocked.last_error = "boom"
        push_goal_notification(blocked)

        items = {
            item["goal_id"]: item for item in drain_outbox(kind="goal")
        }
        payload = items["g-once"]
        assert payload["title"] == "⏸ 闲时目标已阻塞：一次阻塞"
        assert payload["repeat"] == 1

    def test_garbage_repeat_falls_back_to_one(self, setup_test_db):
        blocked = Goal(
            id="g-bad", name="n", description="d", status=GoalStatus.BLOCKED
        )
        blocked.status_reason = {"code": "no-progress", "repeat": "abc"}
        push_goal_notification(blocked)

        items = {
            item["goal_id"]: item for item in drain_outbox(kind="goal")
        }
        assert items["g-bad"]["repeat"] == 1
        assert "次阻塞" not in items["g-bad"]["title"]

    def test_block_reason_fallback_when_no_status_reason(self, setup_test_db):
        blocked = Goal(
            id="g-br", name="n", description="d", status=GoalStatus.BLOCKED
        )
        blocked.block_reason = {"code": "no-progress", "repeat": "2"}
        push_goal_notification(blocked)

        items = {
            item["goal_id"]: item for item in drain_outbox(kind="goal")
        }
        assert "同一原因第 2 次阻塞" in items["g-br"]["title"]
        assert items["g-br"]["repeat"] == 2
