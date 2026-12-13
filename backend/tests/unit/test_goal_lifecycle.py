"""Goal 细粒度生命周期（BLOCKED / DISARMED）单元测试。

覆盖 ``GoalService`` 新增的三个流转动作与 ``BlockReason`` 契约：
- ``block_execution``：PENDING/RUNNING → BLOCKED，落原因码
- ``disarm_execution``：PENDING/PAUSED/BLOCKED → DISARMED
- ``resume_execution``：BLOCKED/DISARMED/PAUSED → PENDING，清原因码
- 非法源状态 / 目标不存在时抛 ``ValueError``
- 续跑驱动遇到不可执行目标时不再自动续轮
"""

from __future__ import annotations

import asyncio
from typing import Dict, List, Optional

import pytest

from backend.domain.autonomous_goals import BlockReason, Goal, GoalStatus
from backend.services.goal_continuation_driver import GoalContinuationDriver
from backend.services.goal_service import GoalService


class MockGoalRepository:
    """内存态 GoalRepository 替身（与 test_goal_service.py 同构）。"""

    def __init__(self) -> None:
        self.goals: Dict[str, Goal] = {}
        self._claimed = set()
        self.released: List[str] = []

    def create(self, goal: Goal) -> Goal:
        self.goals[goal.id] = goal
        return goal

    def get(self, goal_id: str) -> Optional[Goal]:
        return self.goals.get(goal_id)

    def update(self, goal: Goal) -> Goal:
        self.goals[goal.id] = goal
        return goal

    def delete(self, goal_id: str) -> bool:
        return self.goals.pop(goal_id, None) is not None

    def release_claim(self, goal_id: str) -> None:
        self._claimed.discard(goal_id)
        self.released.append(goal_id)


def _make_goal(goal_id: str = "goal-1", status: GoalStatus = GoalStatus.PENDING) -> Goal:
    return Goal(id=goal_id, name="写文档", description="d", status=status)


@pytest.fixture()
def service() -> GoalService:
    repo = MockGoalRepository()
    svc = GoalService()
    svc.goal_repo = repo
    return svc


class TestBlockReason:
    def test_to_dict_shape(self):
        reason = BlockReason(code="no-progress", detail="三轮无推进")
        assert reason.to_dict() == {"code": "no-progress", "detail": "三轮无推进"}

    def test_from_dict_roundtrip(self):
        original = BlockReason(code="user-request", detail="用户手动阻塞")
        restored = BlockReason.from_dict(original.to_dict())
        assert restored == original

    def test_from_dict_none_is_none(self):
        assert BlockReason.from_dict(None) is None

    def test_from_dict_defaults_detail(self):
        restored = BlockReason.from_dict({"code": "round-limit"})
        assert restored.detail == ""


class TestBlockExecution:
    @pytest.mark.asyncio()
    async def test_block_pending_goal(self, service: GoalService):
        goal = service.goal_repo.create(_make_goal(status=GoalStatus.PENDING))

        result = await service.block_execution(
            goal.id, BlockReason(code="no-progress", detail="三轮无推进")
        )

        assert result.status is GoalStatus.BLOCKED
        assert result.block_reason == {
            "code": "no-progress",
            "detail": "三轮无推进",
        }
        assert goal.id in service.goal_repo.released

    @pytest.mark.asyncio()
    async def test_block_running_goal(self, service: GoalService):
        service.goal_repo.create(_make_goal(status=GoalStatus.RUNNING))

        result = await service.block_execution(
            "goal-1", BlockReason(code="dependency-missing", detail="等上游接口")
        )

        assert result.status is GoalStatus.BLOCKED
        assert result.block_reason["code"] == "dependency-missing"

    @pytest.mark.asyncio()
    async def test_block_missing_goal_raises(self, service: GoalService):
        with pytest.raises(ValueError, match="Goal not found"):
            await service.block_execution("nope", BlockReason(code="user-request", detail=""))

    @pytest.mark.asyncio()
    async def test_block_completed_goal_raises(self, service: GoalService):
        service.goal_repo.create(_make_goal(status=GoalStatus.COMPLETED))

        with pytest.raises(ValueError, match="Cannot block goal"):
            await service.block_execution(
                "goal-1", BlockReason(code="user-request", detail="")
            )

    @pytest.mark.asyncio()
    async def test_block_blocked_goal_raises(self, service: GoalService):
        service.goal_repo.create(_make_goal(status=GoalStatus.BLOCKED))

        with pytest.raises(ValueError, match="Cannot block goal"):
            await service.block_execution(
                "goal-1", BlockReason(code="user-request", detail="")
            )


class TestDisarmExecution:
    @pytest.mark.asyncio()
    async def test_disarm_pending_goal(self, service: GoalService):
        service.goal_repo.create(_make_goal(status=GoalStatus.PENDING))

        result = await service.disarm_execution("goal-1")

        assert result.status is GoalStatus.DISARMED
        assert result.block_reason is None

    @pytest.mark.asyncio()
    async def test_disarm_paused_goal(self, service: GoalService):
        service.goal_repo.create(_make_goal(status=GoalStatus.PAUSED))

        result = await service.disarm_execution("goal-1")

        assert result.status is GoalStatus.DISARMED

    @pytest.mark.asyncio()
    async def test_disarm_blocked_goal_clears_reason(self, service: GoalService):
        goal = service.goal_repo.create(_make_goal(status=GoalStatus.BLOCKED))
        goal.block_reason = {"code": "no-progress", "detail": "d"}

        result = await service.disarm_execution("goal-1")

        assert result.status is GoalStatus.DISARMED
        assert result.block_reason is None

    @pytest.mark.asyncio()
    async def test_disarm_running_goal_raises(self, service: GoalService):
        service.goal_repo.create(_make_goal(status=GoalStatus.RUNNING))

        with pytest.raises(ValueError, match="Cannot disarm goal"):
            await service.disarm_execution("goal-1")

    @pytest.mark.asyncio()
    async def test_disarm_missing_goal_raises(self, service: GoalService):
        with pytest.raises(ValueError, match="Goal not found"):
            await service.disarm_execution("nope")


class TestResumeExecution:
    @pytest.mark.asyncio()
    async def test_resume_blocked_goal(self, service: GoalService):
        goal = service.goal_repo.create(_make_goal(status=GoalStatus.BLOCKED))
        goal.block_reason = {"code": "no-progress", "detail": "d"}
        goal.last_error = "boom"

        result = await service.resume_execution("goal-1")

        assert result.status is GoalStatus.PENDING
        assert result.block_reason is None
        assert result.last_error is None

    @pytest.mark.asyncio()
    async def test_resume_disarmed_goal(self, service: GoalService):
        service.goal_repo.create(_make_goal(status=GoalStatus.DISARMED))

        result = await service.resume_execution("goal-1")

        assert result.status is GoalStatus.PENDING

    @pytest.mark.asyncio()
    async def test_resume_paused_goal(self, service: GoalService):
        service.goal_repo.create(_make_goal(status=GoalStatus.PAUSED))

        result = await service.resume_execution("goal-1")

        assert result.status is GoalStatus.PENDING

    @pytest.mark.asyncio()
    async def test_resume_running_goal_raises(self, service: GoalService):
        service.goal_repo.create(_make_goal(status=GoalStatus.RUNNING))

        with pytest.raises(ValueError, match="Cannot resume goal"):
            await service.resume_execution("goal-1")

    @pytest.mark.asyncio()
    async def test_resume_missing_goal_raises(self, service: GoalService):
        with pytest.raises(ValueError, match="Goal not found"):
            await service.resume_execution("nope")


class TestGoalSerialization:
    def test_block_reason_roundtrips_through_dict(self):
        goal = _make_goal(status=GoalStatus.BLOCKED)
        goal.block_reason = {"code": "round-limit", "detail": "到达轮次上限"}

        restored = Goal.from_dict(goal.to_dict())

        assert restored.status is GoalStatus.BLOCKED
        assert restored.block_reason == {
            "code": "round-limit",
            "detail": "到达轮次上限",
        }

    def test_old_payload_without_block_reason_is_accepted(self):
        data = _make_goal().to_dict()
        data.pop("block_reason", None)

        restored = Goal.from_dict(data)

        assert restored.block_reason is None


class TestDriverStopsOnNonExecutableGoal:
    """续跑驱动遇到 BLOCKED / DISARMED / 终态目标时应停手并解除 armed。"""

    @pytest.mark.asyncio()
    async def test_blocked_goal_disarms_driver(self):
        driver = GoalContinuationDriver(
            goal_status_resolver=lambda _gid: GoalStatus.BLOCKED
        )
        try:
            driver._target_repo.upsert("sess-1", "goal-1")
            driver.arm("sess-1", "goal-1")

            assert driver._target_is_runnable("sess-1", driver._target_repo.get("sess-1")) is False
            assert driver.is_armed("sess-1") is False
        finally:
            driver.reset()

    @pytest.mark.asyncio()
    async def test_disarmed_goal_stops_continuation(self):
        driver = GoalContinuationDriver(
            goal_status_resolver=lambda _gid: GoalStatus.DISARMED
        )
        try:
            driver._target_repo.upsert("sess-1", "goal-1")
            driver.arm("sess-1", "goal-1")

            assert driver._target_is_runnable("sess-1", driver._target_repo.get("sess-1")) is False
        finally:
            driver.reset()

    @pytest.mark.asyncio()
    async def test_missing_goal_is_non_executable(self):
        driver = GoalContinuationDriver(goal_status_resolver=lambda _gid: None)
        try:
            driver._target_repo.upsert("sess-1", "goal-1")
            driver.arm("sess-1", "goal-1")

            assert driver._target_is_runnable("sess-1", driver._target_repo.get("sess-1")) is False
        finally:
            driver.reset()

    @pytest.mark.asyncio()
    async def test_running_goal_is_executable(self):
        driver = GoalContinuationDriver(
            goal_status_resolver=lambda _gid: GoalStatus.RUNNING
        )
        try:
            driver._target_repo.upsert("sess-1", "goal-1")
            driver.arm("sess-1", "goal-1")

            assert driver._target_is_runnable("sess-1", driver._target_repo.get("sess-1")) is True
            assert driver.is_armed("sess-1") is True
        finally:
            driver.reset()


class TestGoalStatusMembers:
    def test_new_statuses_exist(self):
        assert GoalStatus.BLOCKED.value == "blocked"
        assert GoalStatus.DISARMED.value == "disarmed"

    def test_blocked_is_distinct_from_paused(self):
        assert GoalStatus.BLOCKED is not GoalStatus.PAUSED
        assert GoalStatus.DISARMED is not GoalStatus.PAUSED


class TestLifecycleEndpoints:
    """``POST /goals/{id}/block|resume|disarm`` 端点行为。"""

    @pytest.mark.asyncio()
    async def test_block_endpoint_returns_blocked_goal(self, client, monkeypatch):
        from backend.api import autonomous_goals_router as router_mod

        repo = MockGoalRepository()
        repo.create(_make_goal(status=GoalStatus.PENDING))
        svc = GoalService()
        svc.goal_repo = repo
        monkeypatch.setattr(router_mod, "_get_goal_service", lambda: svc)

        resp = await client.post(
            "/api/v1/goals/goal-1/block",
            json={"code": "no-progress", "detail": "三轮无推进"},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "blocked"
        assert body["block_reason"] == {
            "code": "no-progress",
            "detail": "三轮无推进",
        }

    @pytest.mark.asyncio()
    async def test_block_endpoint_unknown_goal_is_400(self, client, monkeypatch):
        from backend.api import autonomous_goals_router as router_mod

        svc = GoalService()
        svc.goal_repo = MockGoalRepository()
        monkeypatch.setattr(router_mod, "_get_goal_service", lambda: svc)

        resp = await client.post(
            "/api/v1/goals/nope/block",
            json={"code": "user-request", "detail": ""},
        )

        assert resp.status_code == 400

    @pytest.mark.asyncio()
    async def test_resume_endpoint_returns_pending_goal(self, client, monkeypatch):
        from backend.api import autonomous_goals_router as router_mod

        goal = _make_goal(status=GoalStatus.BLOCKED)
        goal.block_reason = {"code": "no-progress", "detail": "d"}
        repo = MockGoalRepository()
        repo.create(goal)
        svc = GoalService()
        svc.goal_repo = repo
        monkeypatch.setattr(router_mod, "_get_goal_service", lambda: svc)

        resp = await client.post("/api/v1/goals/goal-1/resume")

        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "pending"
        assert body["block_reason"] is None

    @pytest.mark.asyncio()
    async def test_resume_endpoint_rejects_running_goal(self, client, monkeypatch):
        from backend.api import autonomous_goals_router as router_mod

        repo = MockGoalRepository()
        repo.create(_make_goal(status=GoalStatus.RUNNING))
        svc = GoalService()
        svc.goal_repo = repo
        monkeypatch.setattr(router_mod, "_get_goal_service", lambda: svc)

        resp = await client.post("/api/v1/goals/goal-1/resume")

        assert resp.status_code == 400


class TestWaitEndpoints:
    """``POST/DELETE /goals/{id}/wait``（G9）端点行为。"""

    def _svc(self) -> GoalService:
        repo = MockGoalRepository()
        repo.create(_make_goal(status=GoalStatus.PENDING))
        svc = GoalService()
        svc.goal_repo = repo
        return svc

    @pytest.mark.asyncio()
    async def test_wait_endpoint_enters_waiting(self, client, monkeypatch):
        from backend.api import autonomous_goals_router as router_mod

        svc = self._svc()
        monkeypatch.setattr(router_mod, "_get_goal_service", lambda: svc)

        resp = await client.post(
            "/api/v1/goals/goal-1/wait",
            json={"kind": "seconds", "seconds": 60, "reason": "等构建"},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "waiting"
        assert body["wait_on"]["kind"] == "seconds"
        assert body["wait_on"]["seconds"] == 60
        assert "since" in body["wait_on"]

    @pytest.mark.asyncio()
    async def test_wait_endpoint_invalid_kind_payload_is_400(
        self, client, monkeypatch
    ):
        from backend.api import autonomous_goals_router as router_mod

        svc = self._svc()
        monkeypatch.setattr(router_mod, "_get_goal_service", lambda: svc)

        # kind=job 缺 job_id（且未注入注册表）→ 服务层校验拒绝
        resp = await client.post(
            "/api/v1/goals/goal-1/wait", json={"kind": "job"}
        )

        assert resp.status_code == 400

    @pytest.mark.asyncio()
    async def test_wait_endpoint_unknown_kind_is_422(self, client, monkeypatch):
        from backend.api import autonomous_goals_router as router_mod

        svc = self._svc()
        monkeypatch.setattr(router_mod, "_get_goal_service", lambda: svc)

        resp = await client.post(
            "/api/v1/goals/goal-1/wait", json={"kind": "bogus"}
        )

        assert resp.status_code == 422

    @pytest.mark.asyncio()
    async def test_resolve_wait_returns_pending(self, client, monkeypatch):
        from backend.api import autonomous_goals_router as router_mod

        svc = self._svc()
        monkeypatch.setattr(router_mod, "_get_goal_service", lambda: svc)
        await client.post(
            "/api/v1/goals/goal-1/wait", json={"kind": "seconds", "seconds": 60}
        )

        resp = await client.delete("/api/v1/goals/goal-1/wait")

        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "pending"
        assert body["wait_on"] is None

    @pytest.mark.asyncio()
    async def test_create_goal_with_quality_gates(self, client, monkeypatch):
        from backend.api import autonomous_goals_router as router_mod

        svc = self._svc()
        monkeypatch.setattr(router_mod, "_get_goal_service", lambda: svc)

        resp = await client.post(
            "/api/v1/goals",
            json={
                "name": "门禁目标",
                "description": "d",
                "quality_gates": [
                    {"command": "pytest -q", "max_attempts": 2},
                    {"command": "ruff check .", "timeout_s": 30},
                ],
            },
        )

        assert resp.status_code == 201
        gates = resp.json()["quality_gates"]
        assert [g["command"] for g in gates] == ["pytest -q", "ruff check ."]
        assert gates[0]["max_attempts"] == 2
        assert gates[1]["timeout_s"] == 30


def test_event_loop_not_leaked():
    """防回归：驱动不该留下未收敛的 asyncio 任务。"""

    async def _run() -> None:
        driver = GoalContinuationDriver(
            goal_status_resolver=lambda _gid: GoalStatus.BLOCKED
        )
        driver._target_repo.upsert("sess-1", "goal-1")
        driver.arm("sess-1", "goal-1")
        await asyncio.sleep(0)
        driver.reset()

    asyncio.run(_run())
