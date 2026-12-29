"""v57 目标生命周期 P1 测试：验收与预算护栏。

覆盖：
- verifier parse-failed 来源 / 证据窗口 prompt / not_met 与解析失败熔断（分开计数）
- 轮内预算硬栅栏判据 `_round_budget_exceeded`
- 无进展 nudge（派生口径 + 注入）
- 显式预算识别（纯函数 + create_goal 只收紧语义）
- append_checkpoints（服务）与定义漂移护栏（续跑路径）
"""
# ruff: noqa: DTZ001, DTZ003 — 测试夹具使用合成时间，不依赖主机时区。

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

import pytest

from backend.domain.autonomous_goals import (
    Checkpoint,
    CheckpointType,
    ExecutionBudget,
    ExecutionRound,
    Goal,
    GoalContract,
    GoalReasonCode,
    GoalStatus,
)
from backend.services.checkpoint_manager import CheckpointReport
from backend.services.goal_budget_infer import infer_explicit_budget
from backend.services.goal_service import GoalService
from backend.services.goal_verifier import (
    VerifierVerdict,
    _parse_verdict,
    build_verifier_prompt,
)


class _Repo:
    """内存 GoalRepository 替身（最小可用面）。"""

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
        return True


def _service(repo: _Repo) -> GoalService:
    return GoalService(goal_repository=repo)


def _round(number: int, **kwargs: Any) -> ExecutionRound:
    defaults: Dict[str, Any] = {
        "round_number": number,
        "started_at": datetime(2026, 1, 1),
        "completed_at": datetime(2026, 1, 1),
        "tasks_executed": 1,
        "tasks_succeeded": 1,
    }
    defaults.update(kwargs)
    return ExecutionRound(**defaults)


def _report() -> CheckpointReport:
    return CheckpointReport(
        total=1, passed=0, failed=1, pending=0, results=[], progress_percentage=0.0
    )


# ─── G1 verifier ────────────────────────────────────────────────────


class TestVerifierParseFailed:
    def test_parse_verdict_unparseable_marks_parse_failed(self):
        fallback = VerifierVerdict(is_complete=False, confidence=0.3, source="heuristic")
        verdict = _parse_verdict("garbage text", fallback=fallback)
        assert verdict.is_complete is False  # 启发式结果保留（fail-open）
        assert verdict.confidence == 0.0
        assert verdict.source == "parse-failed"
        assert verdict.vetoes() is False  # 仍不能否决

    def test_parse_failed_keeps_heuristic_complete_result(self):
        fallback = VerifierVerdict(is_complete=True, confidence=1.0, source="heuristic")
        verdict = _parse_verdict("not json at all", fallback=fallback)
        assert verdict.is_complete is True
        assert verdict.source == "parse-failed"

    def test_prompt_evidence_window(self):
        goal = Goal(
            id="g", name="n", description="d",
            rounds=[
                _round(1, tool_activity=False),
                _round(
                    2,
                    verifier_verdict="not_met",
                    gate_failure={"command": "pytest -q", "exit_code": 1},
                ),
            ],
        )
        prompt = build_verifier_prompt(goal, _report())
        assert "本轮无工具动作" in prompt
        assert "上轮复核：not_met" in prompt
        assert "门禁失败：pytest -q" in prompt


class TestVerifierStreaks:
    def test_consecutive_not_met_streak_counts_and_breaks(self):
        rounds = [
            _round(1, verifier_verdict="not_met", verifier_source="llm"),
            _round(2, verifier_verdict="not_met", verifier_source="llm"),
            _round(3),  # 没跑 verifier：跳过不打断
            _round(4, verifier_verdict="not_met", verifier_source="heuristic"),
        ]
        assert GoalService._consecutive_not_met_streak(rounds) == 3
        rounds.append(_round(5, verifier_verdict="complete", verifier_source="llm"))
        assert GoalService._consecutive_not_met_streak(rounds) == 0

    def test_failed_and_parse_failed_skipped_in_not_met_streak(self):
        rounds = [
            _round(1, verifier_verdict="not_met", verifier_source="failed"),
            _round(2, verifier_verdict="not_met", verifier_source="parse-failed"),
        ]
        assert GoalService._consecutive_not_met_streak(rounds) == 0

    def test_parse_failure_streak(self):
        rounds = [
            _round(1, verifier_source="parse-failed"),
            _round(2),
            _round(3, verifier_source="parse-failed"),
            _round(4, verifier_source="parse-failed"),
        ]
        assert GoalService._verifier_parse_failure_streak(rounds) == 3
        # 调用失败不混入解析失败计数
        rounds2 = [
            _round(1, verifier_source="failed"),
            _round(2, verifier_source="failed"),
            _round(3, verifier_source="parse-failed"),
        ]
        assert GoalService._verifier_parse_failure_streak(rounds2) == 1
        assert GoalService._verifier_failure_streak(rounds2) == 0

    def test_breaker_not_met_threshold(self):
        svc = _service(_Repo())
        rounds = [
            _round(i, verifier_verdict="not_met", verifier_source="llm")
            for i in range(1, 6)
        ]
        goal = Goal(id="g", name="n", description="d", rounds=rounds)
        result = svc._round_breaker_reason(goal, _report())
        assert result is not None
        code, detail = result
        assert code == GoalReasonCode.VERIFIER_IMPOSSIBLE
        assert "not_met" in detail

    def test_breaker_parse_failure_threshold(self):
        svc = _service(_Repo())
        rounds = [
            _round(i, verifier_source="parse-failed") for i in range(1, 4)
        ]
        goal = Goal(id="g", name="n", description="d", rounds=rounds)
        result = svc._round_breaker_reason(goal, _report())
        assert result is not None
        assert result[0] == GoalReasonCode.VERIFIER_IMPOSSIBLE
        assert "解析失败" in result[1]

    def test_breaker_no_false_positive_mixed_sources(self):
        svc = _service(_Repo())
        rounds = [
            _round(1, verifier_source="failed"),
            _round(2, verifier_source="parse-failed"),
            _round(3, verifier_source="failed"),
            _round(4, verifier_source="parse-failed"),
        ]
        goal = Goal(id="g", name="n", description="d", rounds=rounds)
        assert svc._round_breaker_reason(goal, _report()) is None


# ─── G2 轮内预算硬栅栏 ───────────────────────────────────────────────


class TestRoundBudgetFence:
    def setup_method(self):
        self.svc = _service(_Repo())

    def test_token_budget_exceeded(self):
        goal = Goal(
            id="g", name="n", description="d",
            budget=ExecutionBudget(max_tokens=1000),
            total_tokens_used=900,
        )
        exceeded = self.svc._round_budget_exceeded(goal, 100, 5.0)
        assert exceeded is not None
        assert exceeded[0] == GoalReasonCode.TOKEN_BUDGET

    def test_time_budget_exceeded(self):
        done_round = ExecutionRound(
            round_number=1,
            started_at=datetime(2026, 1, 1, 0, 0),
            completed_at=datetime(2026, 1, 1, 0, 50),
        )
        goal = Goal(
            id="g", name="n", description="d",
            budget=ExecutionBudget(max_hours=1.0, max_tokens=10**9),
            rounds=[done_round],  # 50 分钟活跃
        )
        # + 15 分钟 → 65 分钟 > 60 分钟
        exceeded = self.svc._round_budget_exceeded(goal, 0, 900.0)
        assert exceeded is not None
        assert exceeded[0] == GoalReasonCode.TIME_BUDGET

    def test_under_budget_returns_none(self):
        goal = Goal(
            id="g", name="n", description="d",
            budget=ExecutionBudget(max_hours=8.0, max_tokens=10**6),
        )
        assert self.svc._round_budget_exceeded(goal, 500, 60.0) is None


# ─── G3 无进展 nudge ────────────────────────────────────────────────


class TestNoProgressNudge:
    def test_derived_streak(self):
        r_ok = _round(1, tasks_succeeded=1, checkpoints_verified=0)
        r_zero = _round(2, tasks_succeeded=0, checkpoints_verified=0)
        assert GoalService._derived_no_progress_streak([r_ok]) == 0
        assert GoalService._derived_no_progress_streak([r_ok, r_zero]) == 1
        assert (
            GoalService._derived_no_progress_streak(
                [r_ok, r_zero, _round(3, tasks_succeeded=0, checkpoints_verified=0)]
            )
            == 2
        )

    def test_checkpoint_progress_breaks_streak(self):
        rounds = [
            _round(1, tasks_succeeded=0, checkpoints_verified=1),
        ]
        assert GoalService._derived_no_progress_streak(rounds) == 0

    def test_usage_limited_round_is_breakpoint(self):
        rounds = [
            _round(1, tasks_succeeded=0, checkpoints_verified=0),
            _round(
                2, tasks_succeeded=0, checkpoints_verified=0,
                usage_limited={"recoverable_at": "2026-01-01T01:00:00+00:00"},
            ),
        ]
        assert GoalService._derived_no_progress_streak(rounds) == 0

    def test_nudge_injected_into_round_request(self):
        goal = Goal(
            id="g", name="n", description="主描述",
            rounds=[
                _round(1, tasks_succeeded=1, checkpoints_verified=0),
                _round(2, tasks_succeeded=0, checkpoints_verified=0),
            ],
        )
        text, _ = GoalService._round_request_text(goal, 3)
        assert "[无进展提醒]" in text
        assert "最近 1 轮" in text
        goal_ok = Goal(id="g2", name="n", description="主描述", rounds=[_round(1)])
        text2, _ = GoalService._round_request_text(goal_ok, 2)
        assert "[无进展提醒]" not in text2


# ─── G4 显式预算识别 ────────────────────────────────────────────────


class TestBudgetInference:
    def test_rounds_explicit(self):
        assert infer_explicit_budget("最多 20 轮完成迭代") == {"max_rounds": 20}
        assert infer_explicit_budget("请 3 轮以内收敛") == {"max_rounds": 3}

    def test_hours_explicit(self):
        assert infer_explicit_budget("2 小时内完成") == {"max_hours": 2.0}
        assert infer_explicit_budget("不超过 1.5 小时") == {"max_hours": 1.5}

    def test_minutes_and_days(self):
        assert infer_explicit_budget("30 分钟内给出结论") == {"max_hours": 0.5}
        # 2 天 → 48h 钳到 24h 上限
        assert infer_explicit_budget("2 天内完成") == {"max_hours": 24.0}

    def test_tokens_explicit(self):
        assert infer_explicit_budget("最多消耗 50 万 tokens") == {"max_tokens": 500000}
        assert infer_explicit_budget("500000 tokens 以内") == {"max_tokens": 500000}

    def test_vague_or_unbounded_words_not_inferred(self):
        assert infer_explicit_budget("尽快完成，别太贵，省着点用") == {}
        assert infer_explicit_budget("三小时内搞定") == {}  # 中文数字不识别
        assert infer_explicit_budget("大约 20 轮左右吧") == {}  # 无显式边界词

    def test_empty_input(self):
        assert infer_explicit_budget("") == {}


class TestCreateGoalBudgetTighten:
    def setup_method(self):
        self.repo = _Repo()
        self.svc = _service(self.repo)

    @pytest.mark.asyncio()
    async def test_inferred_hours_applied_when_stricter(self):
        goal = await self.svc.create_goal(
            name="g", description="请在 2 小时内完成这份报告"
        )
        assert goal.budget.max_hours == 2.0

    @pytest.mark.asyncio()
    async def test_explicit_user_budget_not_loosened(self):
        goal = await self.svc.create_goal(
            name="g",
            description="2 小时内完成",
            budget=ExecutionBudget(max_hours=1.0),
        )
        assert goal.budget.max_hours == 1.0  # 只收紧，不放宽

    @pytest.mark.asyncio()
    async def test_default_not_loosened_by_looser_text(self):
        goal = await self.svc.create_goal(
            name="g", description="最多 50 轮也没关系"
        )
        assert goal.budget.max_rounds == 10  # 默认 10 < 50 → 不覆盖

    @pytest.mark.asyncio()
    async def test_contract_text_also_considered(self):
        goal = await self.svc.create_goal(
            name="g",
            description="整理文献",
            contract=GoalContract(stop_when="超过 50 万 tokens 即停止"),
        )
        assert goal.budget.max_tokens == 500000

    @pytest.mark.asyncio()
    async def test_no_inference_keeps_defaults(self):
        goal = await self.svc.create_goal(
            name="g", description="把笔记整理成文章，尽量做好"
        )
        assert goal.budget.max_rounds == 10
        assert goal.budget.max_hours == 8.0
        assert goal.budget.max_tokens == 1_000_000


# ─── G5 append_checkpoints + definition drift ───────────────────────


class TestAppendCheckpoints:
    def setup_method(self):
        self.repo = _Repo()
        self.svc = _service(self.repo)

    @pytest.mark.asyncio()
    async def test_append_and_digest_refresh(self):
        goal = await self.svc.create_goal(name="g", description="d")
        old_digest = goal.approved_digest
        cp = Checkpoint(
            id="cp_x", type=CheckpointType.CUSTOM, description="新验收项"
        )
        updated = await self.svc.append_checkpoints(goal.id, [cp])
        assert [c.id for c in updated.checkpoints] == ["cp_x"]
        assert updated.approved_digest != old_digest

    @pytest.mark.asyncio()
    async def test_duplicate_or_empty_rejected(self):
        goal = await self.svc.create_goal(
            name="g", description="d",
            checkpoints=[
                Checkpoint(id="cp_1", type=CheckpointType.CUSTOM, description="已有")
            ],
        )
        dup = Checkpoint(id="cp_1", type=CheckpointType.CUSTOM, description="dup")
        with pytest.raises(ValueError, match="non-empty"):
            await self.svc.append_checkpoints(goal.id, [dup])
        with pytest.raises(ValueError, match="non-empty"):
            await self.svc.append_checkpoints(goal.id, [])

    @pytest.mark.asyncio()
    async def test_terminal_goal_rejected(self):
        goal = await self.svc.create_goal(name="g", description="d")
        goal.status = GoalStatus.COMPLETED
        cp = Checkpoint(id="cp_t", type=CheckpointType.CUSTOM, description="x")
        with pytest.raises(ValueError, match="terminal"):
            await self.svc.append_checkpoints(goal.id, [cp])

    @pytest.mark.asyncio()
    async def test_limit_exceeded_rejected(self):
        many = [
            Checkpoint(id=f"cp_{i}", type=CheckpointType.CUSTOM, description=f"c{i}")
            for i in range(29)
        ]
        goal = await self.svc.create_goal(
            name="g", description="d", checkpoints=many
        )
        extra = [
            Checkpoint(id="cp_a", type=CheckpointType.CUSTOM, description="a"),
            Checkpoint(id="cp_b", type=CheckpointType.CUSTOM, description="b"),
        ]
        with pytest.raises(ValueError, match="limit"):
            await self.svc.append_checkpoints(goal.id, extra)


class TestDefinitionDrift:
    def setup_method(self):
        self.repo = _Repo()
        self.svc = _service(self.repo)

    @pytest.mark.asyncio()
    async def test_drift_detail_matches_after_create(self):
        goal = await self.svc.create_goal(name="g", description="d")
        assert GoalService._definition_drift_detail(goal) is None

    @pytest.mark.asyncio()
    async def test_continuation_blocks_on_drift(self):
        goal = await self.svc.create_goal(name="g", description="d")
        # 绕过 update_goal 直接改定义字段并落库 → digest 不再匹配
        goal.description = "被偷偷改掉了"
        self.repo.update(goal)
        outcome = await self.svc.run_single_round(goal.id)
        assert outcome == "blocked"
        stored = self.repo.get(goal.id)
        assert stored.status is GoalStatus.BLOCKED
        assert stored.status_reason
        assert stored.status_reason["code"] == GoalReasonCode.DEFINITION_DRIFT

    @pytest.mark.asyncio()
    async def test_legacy_goal_without_digest_skips_fence(self):
        goal = await self.svc.create_goal(name="g", description="d")
        goal.approved_digest = None
        goal.description = "旧目标无指纹"
        self.repo.update(goal)
        assert GoalService._definition_drift_detail(goal) is None
