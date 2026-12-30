"""v56 目标生命周期 P0 测试：正确性修补 + 提案/确认/验收闭环。

覆盖：
- GoalContract / approved_digest 领域行为
- 验收状态机（accept / reject / 完成分流 / 交付摘要）
- 无检查点的 verifier 完成判定
- prompt 注入（契约 / 检查点清单 / 验收驳回反馈）
- resolve_met_waits（WAITING 悬空兜底）
- run_single_round 条件复核 + awaiting 跳过
- 条件评估异常容错 / 时间窗时区解析
- goal_draft 提案工具
- REST：校验加固（条件/时间窗/时区）、PUT status 拒绝、generate-checkpoints
  覆盖保护、报告 rounds、列表 total、accept/reject、提案 confirm/dismiss/preview
"""
# ruff: noqa: DTZ001, DTZ003 — 测试夹具使用合成时间，不依赖主机时区。

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock

import pytest

from backend.domain.autonomous_goals import (
    Checkpoint,
    CheckpointType,
    ExecutionRound,
    Goal,
    GoalContract,
    GoalReasonCode,
    GoalStatus,
    TimeWindow,
)
from backend.domain.execution_conditions import ConditionType, ExecutionCondition
from backend.services.checkpoint_manager import CheckpointReport
from backend.services.goal_digest import compute_approved_digest
from backend.services.goal_service import GoalService
from backend.services.goal_verifier import VerifierVerdict
from backend.utils.timezones import utc_now


class _Repo:
    """内存 GoalRepository 替身（覆盖 v56 新增方法）。"""

    def __init__(self) -> None:
        self.goals: Dict[str, Goal] = {}

    def create(self, goal: Goal) -> Goal:
        self.goals[goal.id] = goal
        return goal

    def get(self, goal_id: str) -> Optional[Goal]:
        return self.goals.get(goal_id)

    def list_all(self, status=None, limit=50, offset=0) -> List[Goal]:
        rows = list(self.goals.values())
        if status:
            rows = [g for g in rows if g.status == status]
        return rows[offset : offset + limit]

    def count(self, status=None) -> int:
        return len(
            [g for g in self.goals.values() if status is None or g.status == status]
        )

    def update(self, goal: Goal) -> Goal:
        self.goals[goal.id] = goal
        goal.revision = int(goal.revision) + 1
        return goal

    def update_cas(self, goal: Goal, expected_revision: int) -> bool:
        if int(goal.revision) != int(expected_revision):
            return False
        goal.revision = int(goal.revision) + 1
        self.goals[goal.id] = goal
        return True

    def delete(self, goal_id: str) -> bool:
        return self.goals.pop(goal_id, None) is not None

    def release_claim(self, goal_id: str) -> None:
        pass

    def try_claim(self, goal_id: str, lease_seconds: int = 120):
        return self.goals.get(goal_id)

    def heartbeat_lease(self, goal_id: str, lease_seconds: int = 120) -> None:
        pass

    def try_update_terminal_status(
        self, goal_id, new_status, completed_at=None, last_error=None, degradation_level=None
    ) -> bool:
        goal = self.goals.get(goal_id)
        if goal is None or goal.status in (
            GoalStatus.COMPLETED,
            GoalStatus.FAILED,
            GoalStatus.CANCELLED,
        ):
            return False
        goal.status = GoalStatus(new_status)
        if completed_at:
            goal.completed_at = datetime.fromisoformat(completed_at)
        return True

    def transition_to_awaiting_acceptance(
        self, goal_id: str, delivery_summary: Optional[str]
    ) -> bool:
        goal = self.goals.get(goal_id)
        if goal is None or not goal.require_acceptance:
            return False
        if goal.status not in (
            GoalStatus.RUNNING,
            GoalStatus.PENDING,
            GoalStatus.PAUSED,
        ):
            return False
        goal.status = GoalStatus.AWAITING_ACCEPTANCE
        goal.delivery_summary = delivery_summary
        return True

    def find_waiting_goals(self) -> List[Goal]:
        return [g for g in self.goals.values() if g.status is GoalStatus.WAITING]


def _report(total=2, passed=2, pct=100.0) -> CheckpointReport:
    return CheckpointReport(
        total=total,
        passed=passed,
        failed=total - passed,
        pending=0,
        results=[],
        progress_percentage=pct,
    )


def _service(repo: _Repo, verifier=None) -> GoalService:
    return GoalService(goal_repository=repo, verifier=verifier)


# ─── 领域：契约与指纹 ───────────────────────────────────────────────


class TestGoalContract:
    def test_roundtrip_and_empty_normalization(self):
        contract = GoalContract(
            outcome="测试全绿", verification="pytest -q", constraints="不联网"
        )
        data = contract.to_dict()
        assert data["outcome"] == "测试全绿"
        restored = GoalContract.from_dict(data)
        assert restored == contract
        assert GoalContract.from_dict({"outcome": " ", "stop_when": ""}) is None
        assert GoalContract.from_dict(None) is None

    def test_approved_digest_stable_and_sensitive(self):
        goal = Goal(
            id="g1", name="n", description="d",
            contract=GoalContract(outcome="x"),
        )
        first = compute_approved_digest(goal)
        assert compute_approved_digest(goal) == first
        goal.description = "d2"
        assert compute_approved_digest(goal) != first
        # 检查点 verified 状态变化不改变指纹（非定义字段）
        goal2 = Goal(
            id="g2", name="n", description="d",
            checkpoints=[
                Checkpoint(id="c1", type=CheckpointType.FILE, description="f", file_path="a", verified=False)
            ],
        )
        d1 = compute_approved_digest(goal2)
        goal2.checkpoints[0].verified = True
        assert compute_approved_digest(goal2) == d1


# ─── 服务：创建 / 验收 / 交付摘要 ────────────────────────────────────


class TestGoalServiceV56:
    def setup_method(self):
        self.repo = _Repo()
        self.service = _service(self.repo)

    @pytest.mark.asyncio()
    async def test_create_goal_persists_contract_checkpoints_acceptance(self):
        cp = Checkpoint(
            id="cp_1", type=CheckpointType.FILE,
            description="README 存在", file_path="README.md",
        )
        goal = await self.service.create_goal(
            name="g", description="d",
            checkpoints=[cp],
            contract=GoalContract(outcome="完成"),
            require_acceptance=True,
        )
        assert goal.checkpoints
        assert goal.checkpoints[0].id == "cp_1"
        assert goal.contract is not None
        assert goal.contract.outcome == "完成"
        assert goal.require_acceptance is True
        assert goal.approved_digest
        assert len(goal.approved_digest) == 16
        assert "contract" in goal.to_dict()

    @pytest.mark.asyncio()
    async def test_empty_contract_normalized_to_none(self):
        goal = await self.service.create_goal(
            name="g", description="d", contract=GoalContract()
        )
        assert goal.contract is None

    @pytest.mark.asyncio()
    async def test_accept_goal_flow(self):
        goal = await self.service.create_goal(
            name="g", description="d", require_acceptance=True
        )
        goal.status = GoalStatus.AWAITING_ACCEPTANCE
        accepted = await self.service.accept_goal(goal.id)
        assert accepted.status is GoalStatus.COMPLETED

    @pytest.mark.asyncio()
    async def test_reject_goal_flow_requeues_with_feedback(self):
        goal = await self.service.create_goal(
            name="g", description="d", require_acceptance=True
        )
        goal.status = GoalStatus.AWAITING_ACCEPTANCE
        goal.delivery_summary = "old"
        rejected = await self.service.reject_goal(goal.id, "请补测试")
        assert rejected.status is GoalStatus.PENDING
        assert rejected.acceptance_feedback == "请补测试"
        assert rejected.delivery_summary is None

    @pytest.mark.asyncio()
    async def test_accept_reject_status_guards(self):
        goal = await self.service.create_goal(name="g", description="d")
        with pytest.raises(ValueError, match="awaiting_acceptance"):
            await self.service.accept_goal(goal.id)
        with pytest.raises(ValueError, match="awaiting_acceptance"):
            await self.service.reject_goal(goal.id, "x")
        goal.status = GoalStatus.AWAITING_ACCEPTANCE
        with pytest.raises(ValueError, match="feedback"):
            await self.service.reject_goal(goal.id, "   ")

    @pytest.mark.asyncio()
    async def test_complete_or_await_acceptance_branches(self):
        # require_acceptance=True → 待验收
        goal = await self.service.create_goal(
            name="g", description="d", require_acceptance=True
        )
        goal.status = GoalStatus.RUNNING
        goal.current_round = 1
        outcome = await self.service._complete_or_await_acceptance(
            goal, goal.id, int(goal.revision), _report()
        )
        assert outcome == "awaiting_acceptance"
        assert goal.status is GoalStatus.AWAITING_ACCEPTANCE
        assert goal.delivery_summary
        assert "交付摘要" in goal.delivery_summary

        # require_acceptance=False → 直接完成
        goal2 = await self.service.create_goal(name="g2", description="d")
        goal2.status = GoalStatus.RUNNING
        outcome2 = await self.service._complete_or_await_acceptance(
            goal2, goal2.id, int(goal2.revision), _report()
        )
        assert outcome2 == "completed"
        assert goal2.status is GoalStatus.COMPLETED

    @pytest.mark.asyncio()
    async def test_complete_discards_when_revision_changed(self):
        goal = await self.service.create_goal(name="g", description="d")
        goal.status = GoalStatus.RUNNING
        outcome = await self.service._complete_or_await_acceptance(
            goal, goal.id, int(goal.revision) + 99, _report()
        )
        assert outcome == "discarded"

    def test_delivery_summary_contains_evidence(self):
        cp_ok = Checkpoint(
            id="c1", type=CheckpointType.FILE, description="测试通过",
            file_path="a", verified=True,
        )
        cp_bad = Checkpoint(
            id="c2", type=CheckpointType.FILE, description="文档补齐",
            file_path="b", verified=False,
        )
        round_result = ExecutionRound(
            round_number=1, started_at=datetime(2026, 1, 1), completed_at=datetime(2026, 1, 1),
            tasks_executed=2, tasks_succeeded=1, llm_review="[verifier/llm] 通过",
        )
        goal = Goal(
            id="g", name="n", description="d", current_round=1,
            checkpoints=[cp_ok, cp_bad], rounds=[round_result],
        )
        summary = GoalService._build_delivery_summary(goal, _report(total=2, passed=1, pct=50.0))
        assert "交付摘要" in summary
        assert "50%" in summary
        assert "[✓] 测试通过" in summary
        assert "[✗] 文档补齐" in summary
        assert "verifier" in summary


# ─── 服务：prompt 注入 / 无检查点完成 / 等待扫荡 / 续跑条件复核 ─────


class TestPromptInjectionAndCompletion:
    def setup_method(self):
        self.repo = _Repo()
        self.service = _service(self.repo)

    def test_round_request_text_injects_contract_checkpoints_feedback(self):
        goal = Goal(
            id="g", name="n", description="主描述",
            contract=GoalContract(outcome="产出报告", constraints="只改 docs/"),
            checkpoints=[
                Checkpoint(id="c1", type=CheckpointType.FILE, description="报告存在", file_path="r.md", verified=False),
                Checkpoint(id="c2", type=CheckpointType.FILE, description="旧验收项", file_path="o.md", verified=True),
            ],
            acceptance_feedback="请补充第 3 节",
        )
        text, audit = GoalService._round_request_text(goal, 1)
        assert audit is False
        assert "[完成契约]" in text
        assert "产出报告" in text
        assert "只改 docs/" in text
        assert "[检查点清单]" in text
        assert "报告存在" in text
        assert "旧验收项" not in text  # 已验证检查点不再注入
        assert "[验收驳回]" in text
        assert "请补充第 3 节" in text
        text5, audit5 = GoalService._round_request_text(goal, 5)
        assert audit5 is True
        assert "[终态审计]" in text5

    def test_fresh_context_text_includes_contract(self):
        goal = Goal(
            id="g", name="n", description="d", fresh_context=True,
            contract=GoalContract(outcome="成果X"),
        )
        text, _ = GoalService._round_request_text(goal, 1)
        assert "[完成契约]" in text
        assert "成果X" in text

    @pytest.mark.asyncio()
    async def test_review_completion_no_checkpoints_uses_verifier(self):
        goal = Goal(
            id="g", name="n", description="d",
            rounds=[ExecutionRound(round_number=1, started_at=datetime(2026, 1, 1))],
        )
        report = CheckpointReport(
            total=0, passed=0, failed=0, pending=0, results=[], progress_percentage=0.0
        )
        # verifier 给出 llm 通过 → 完成
        service = _service(self.repo)
        service.verifier = AsyncMock()
        service.verifier.verify = AsyncMock(
            return_value=VerifierVerdict(is_complete=True, confidence=0.9, reasoning="ok", source="llm")
        )
        assert await service._review_completion(goal, report) is True

        # verifier 不可用（heuristic）→ 保守不完成
        service.verifier.verify = AsyncMock(
            return_value=VerifierVerdict(is_complete=False, confidence=0.0, reasoning="", source="heuristic")
        )
        assert await service._review_completion(goal, report) is False

    def test_resolve_met_waits_resolves_met_only(self):
        old = (utc_now() - timedelta(seconds=120)).isoformat()
        met = Goal(
            id="g1", name="n", description="d", status=GoalStatus.WAITING,
            wait_on={"kind": "seconds", "seconds": 60, "since": old},
            status_reason={"code": "wait", "detail": "w"},
        )
        unmet = Goal(
            id="g2", name="n", description="d", status=GoalStatus.WAITING,
            wait_on={"kind": "seconds", "seconds": 3600, "since": utc_now().isoformat()},
        )
        self.repo.goals["g1"] = met
        self.repo.goals["g2"] = unmet
        resolved = self.service.resolve_met_waits()
        assert resolved == 1
        assert met.status is GoalStatus.PENDING
        assert met.wait_on is None
        assert met.status_reason is None
        assert unmet.status is GoalStatus.WAITING

    @pytest.mark.asyncio()
    async def test_run_single_round_condition_unmet_returns_deferred(self):
        from backend.domain.execution_conditions import TriggerMode

        goal = Goal(
            id="g", name="n", description="d", status=GoalStatus.PENDING,
            trigger_mode=TriggerMode.CONDITIONAL,
            execution_conditions=[
                ExecutionCondition(type=ConditionType.IDLE, params={"min_idle_minutes": 15})
            ],
        )
        self.repo.goals[goal.id] = goal
        self.service.time_window_mgr = _AlwaysOpenWindowManager()
        self.service._conditions_allow_continuation = AsyncMock(return_value=False)
        outcome = await self.service.run_single_round(goal.id)
        assert outcome == "deferred"
        assert goal.status is GoalStatus.PENDING
        assert goal.status_reason is not None
        assert goal.status_reason["code"] == GoalReasonCode.CONDITION_UNMET

    @pytest.mark.asyncio()
    async def test_run_single_round_skips_awaiting_acceptance(self):
        goal = Goal(
            id="g", name="n", description="d",
            status=GoalStatus.AWAITING_ACCEPTANCE,
        )
        self.repo.goals[goal.id] = goal
        assert await self.service.run_single_round(goal.id) == "skipped"


class _AlwaysOpenWindowManager:
    """时间窗替身：恒开。"""

    def should_execute_now(self, goal, now=None) -> bool:
        return True

    def is_off_peak(self, time_window, now=None) -> bool:
        return True

    def get_next_execution_time(self, goal, now=None) -> datetime:
        return utc_now()


# ─── 条件评估容错 / 时间窗时区 ───────────────────────────────────────


class _IdleStub:
    def get_idle_minutes(self) -> float:
        return 30.0

    def get_idle_level(self):
        return "deep"


class _FgProbe:
    def __init__(self, active: bool) -> None:
        self.active = active

    def __call__(self) -> bool:
        return self.active


class TestConditionAndWindowHardening:
    def test_condition_evaluation_failure_is_unmet_not_crash(self):
        from backend.services.condition_evaluator import ConditionEvaluator
        from backend.services.time_window_manager import TimeWindowManager

        evaluator = ConditionEvaluator(
            idle_detector=_IdleStub(),
            time_window_manager=TimeWindowManager(),
            foreground_activity_probe=_FgProbe(False),
        )
        bad = ExecutionCondition(type=ConditionType.IDLE, params={"min_idle_minutes": "abc"})
        assert evaluator.evaluate(bad) is False

        bad_tw = ExecutionCondition(
            type=ConditionType.TIME_WINDOW, params={"start": "25:99", "end": "06:00"}
        )
        assert evaluator.evaluate(bad_tw) is False

        bad_res = ExecutionCondition(
            type=ConditionType.RESOURCE, params={"max_cpu_pct": "oops"}
        )
        assert evaluator.evaluate(bad_res) is False

    def test_resolve_now_uses_window_timezone(self):
        from backend.services.time_window_manager import TimeWindowManager

        mgr = TimeWindowManager()
        utc_dt = mgr._resolve_now(TimeWindow(timezone="UTC"))
        assert utc_dt.utcoffset() == timedelta(0)
        sh = mgr._resolve_now(TimeWindow(timezone="Asia/Shanghai"))
        assert sh.utcoffset() == timedelta(hours=8)
        # 非法时区回退本地（不抛错）
        fallback = mgr._resolve_now(TimeWindow(timezone="Not/AZone"))
        assert isinstance(fallback, datetime)

    def test_should_execute_now_uses_active_hours_not_wall_clock(self):
        from backend.domain.autonomous_goals import ExecutionBudget
        from backend.services.time_window_manager import TimeWindowManager

        mgr = TimeWindowManager()
        long_ago = datetime(2020, 1, 1, tzinfo=timezone.utc)  # noqa: UP017 — py3.10 兼容
        round_short = ExecutionRound(
            round_number=1,
            started_at=utc_now() - timedelta(seconds=60),
            completed_at=utc_now(),
        )
        goal = Goal(
            id="g", name="n", description="d",
            time_window=TimeWindow(
                off_peak_start="00:00", off_peak_end="23:59",
                weekends_off_peak=True, timezone="UTC",
            ),
            budget=ExecutionBudget(max_hours=1.0),
            started_at=long_ago,  # 墙钟已远超 max_hours（Phase2 之前会误拦）
            rounds=[round_short],
        )
        now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)  # noqa: UP017 — py3.10 兼容
        assert mgr.should_execute_now(goal, now=now) is True


# ─── 工具：goal_draft ────────────────────────────────────────────────


class _FakeProposalRepo:
    def __init__(self) -> None:
        self.rows: Dict[str, Dict[str, Any]] = {}

    def create(self, proposal_id: str, session_id, payload) -> Dict[str, Any]:
        row = {
            "id": proposal_id,
            "session_id": session_id,
            "payload": payload,
            "status": "pending",
            "created_goal_id": None,
            "created_at": utc_now().isoformat(),
            "updated_at": utc_now().isoformat(),
        }
        self.rows[proposal_id] = row
        return row


class TestGoalDraftTool:
    def _run(self, **kwargs):
        from backend.tools.goal_tool import GoalDraftTool

        repo = _FakeProposalRepo()
        tool = GoalDraftTool(proposal_repo_factory=lambda: repo)
        return tool.execute(**kwargs), repo

    def test_success_returns_proposal_card_payload(self):
        result, repo = self._run(
            name="重构认证",
            description="把认证模块重构为依赖注入",
            contract={"outcome": "测试全绿", "constraints": "不联网"},
            checkpoints=[
                {"type": "command", "description": "pytest 通过", "verification_command": "pytest -q"}
            ],
            quality_gates=[{"command": "ruff check ."}],
        )
        assert result.success is True
        assert "尚未创建目标" in result.output
        pid = result.content["proposal_id"]
        assert pid.startswith("goalprop_")
        assert pid in repo.rows
        payload = repo.rows[pid]["payload"]
        assert payload["name"] == "重构认证"
        assert payload["require_acceptance"] is True  # 对话立项默认人工验收
        assert payload["checkpoints"][0]["verification_command"] == "pytest -q"
        assert payload["quality_gates"][0]["command"] == "ruff check ."

    def test_invalid_payload_returns_readable_error(self):
        result, _repo = self._run(name="x", description="")
        assert result.success is False
        assert "提案校验失败" in result.error

    def test_cross_session_rejected(self):
        from backend.tools.context import (
            ToolExecutionContext,
            reset_tool_context,
            set_tool_context,
        )

        ctx = ToolExecutionContext(
            session_id="sess-a", stream_id="stream", binding_generation=1,
            office_doc_scope=frozenset(),
        )
        token = set_tool_context(ctx)
        try:
            result, _repo = self._run(name="x", description="y", session_id="sess-b")
        finally:
            reset_tool_context(token)
        assert result.success is False
        assert "跨会话" in result.error

    def test_off_peak_turn_rejected(self):
        from backend.domain.off_peak import reset_off_peak_turn, set_off_peak_turn

        token = set_off_peak_turn()
        try:
            result, _repo = self._run(name="x", description="y")
        finally:
            reset_off_peak_turn(token)
        assert result.success is False
        assert "闲时" in result.error

    def test_binds_current_session(self):
        from backend.tools.context import (
            ToolExecutionContext,
            reset_tool_context,
            set_tool_context,
        )

        ctx = ToolExecutionContext(
            session_id="sess-1", stream_id="stream", binding_generation=1,
            office_doc_scope=frozenset(),
        )
        token = set_tool_context(ctx)
        try:
            result, repo = self._run(name="x", description="y")
        finally:
            reset_tool_context(token)
        assert result.success is True
        pid = result.content["proposal_id"]
        assert repo.rows[pid]["session_id"] == "sess-1"
        assert repo.rows[pid]["payload"]["session_id"] == "sess-1"
