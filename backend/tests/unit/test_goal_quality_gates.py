"""批次 2D G8：确定性质量门禁（quality gates）单元测试。

对标 hermes ``GoalGate``：每轮在 LLM verifier 之前跑确定性命令（测试 /
lint / 构建），失败输出直接驱动下一轮；连续同一门禁失败达上限即阻塞。

覆盖：
- ``run_quality_gates`` 纯执行器：无门禁 / 全通过 / 首个失败短路 /
  超时 / 输出尾部截断 / 异常不抛；
- 配置归一化：条数上限、空命令丢弃、attempts/timeout 夹紧；
- 轮次反馈：``_round_request_text`` 注入上一轮门禁失败输出；
- 服务接线：单轮门禁失败写入 ``round.gate_failure``；连续失败达
  ``max_attempts`` 自动 BLOCKED（``gate-failed``）。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import pytest

from backend.data.goal_repository import GoalRepository
from backend.domain.autonomous_goals import (
    ExecutionRound,
    Goal,
    GoalReasonCode,
    GoalStatus,
)
from backend.services.checkpoint_manager import CheckpointReport
from backend.services.goal_gates import (
    DEFAULT_GATE_MAX_ATTEMPTS,
    MAX_GATES,
    MAX_OUTPUT_TAIL_CHARS,
    GateResult,
    gate_fingerprint,
    gate_max_attempts_for,
    normalize_quality_gates,
    run_quality_gates,
)
from backend.services.goal_service import GoalService
from backend.utils.timezones import utc_now

pytestmark = pytest.mark.unit


def _goal(**kwargs: Any) -> Goal:
    base: Dict[str, Any] = {"id": "goal-gates", "name": "n", "description": "d"}
    base.update(kwargs)
    return Goal(**base)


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


def _service() -> GoalService:
    return _StubRoundService(
        goal_repository=GoalRepository(),
        checkpoint_manager=_FakeCheckpoints(),
        time_window_manager=_FakeWindow(),
    )


# ─── 纯执行器 ─────────────────────────────────────────────────────────


class TestRunQualityGates:
    @pytest.mark.asyncio()
    async def test_no_gates_configured_returns_none(self) -> None:
        assert await run_quality_gates(_goal()) is None

    @pytest.mark.asyncio()
    async def test_all_gates_pass_returns_none(self) -> None:
        goal = _goal(
            quality_gates=[{"command": "true"}, {"command": "true"}]
        )
        assert await run_quality_gates(goal) is None

    @pytest.mark.asyncio()
    async def test_first_failure_short_circuits_with_exit_code_and_tail(
        self,
    ) -> None:
        marker = "gate_marker_file"
        goal = _goal(
            quality_gates=[
                {"command": "true"},
                {"command": "echo boom >&2; exit 3"},
                {"command": f"touch {marker}"},  # 失败后不得执行
            ]
        )
        result = await run_quality_gates(goal)

        assert isinstance(result, GateResult)
        assert result.passed is False
        assert result.exit_code == 3
        assert "boom" in result.output_tail

    @pytest.mark.asyncio()
    async def test_timeout_marks_timed_out(self) -> None:
        goal = _goal(
            quality_gates=[{"command": "sleep 5", "timeout_s": 0.3}]
        )
        result = await run_quality_gates(goal)

        assert result is not None
        assert result.passed is False
        assert result.timed_out is True
        assert result.exit_code is None

    @pytest.mark.asyncio()
    async def test_output_tail_is_bounded(self) -> None:
        goal = _goal(
            quality_gates=[
                {"command": "yes x | head -c 20000; exit 1"}
            ]
        )
        result = await run_quality_gates(goal)

        assert result is not None
        assert result.passed is False
        assert len(result.output_tail) <= MAX_OUTPUT_TAIL_CHARS

    @pytest.mark.asyncio()
    async def test_runner_never_raises(self) -> None:
        goal = _goal(quality_gates=[{"command": "true"}])
        # 不存在的 cwd 让 subprocess 创建失败 —— 必须收口为失败结果。
        result = await run_quality_gates(goal, cwd="/nonexistent-dir-xyz-2d")

        assert result is not None
        assert result.passed is False


# ─── 配置归一化 ───────────────────────────────────────────────────────


class TestNormalizeQualityGates:
    def test_drops_blank_and_clamps_to_max(self) -> None:
        raw = [{"command": f"cmd-{i}"} for i in range(MAX_GATES + 3)]
        raw.append({"command": "   "})
        raw.append({"description": "无命令"})

        normalized = normalize_quality_gates(raw)

        assert len(normalized) == MAX_GATES
        assert [g["command"] for g in normalized] == [
            f"cmd-{i}" for i in range(MAX_GATES)
        ]

    def test_clamps_attempts_and_timeout(self) -> None:
        normalized = normalize_quality_gates(
            [
                {
                    "command": "pytest -q",
                    "max_attempts": 99,
                    "timeout_s": 99999,
                },
                {"command": "ruff check .", "max_attempts": -1},
            ]
        )

        assert normalized[0]["max_attempts"] == 10
        assert normalized[0]["timeout_s"] == 600
        assert normalized[1]["max_attempts"] == 1

    def test_none_and_malformed_input(self) -> None:
        assert normalize_quality_gates(None) == []
        assert normalize_quality_gates([{}, "oops", None]) == []  # type: ignore[list-item]

    def test_max_attempts_lookup_by_command(self) -> None:
        gates = normalize_quality_gates(
            [{"command": "pytest -q", "max_attempts": 5}]
        )
        assert gate_max_attempts_for(gates, "pytest -q") == 5
        assert (
            gate_max_attempts_for(gates, "ruff check .")
            == DEFAULT_GATE_MAX_ATTEMPTS
        )


# ─── 轮次反馈 ─────────────────────────────────────────────────────────


class TestGateFeedback:
    def test_round_request_text_includes_previous_gate_failure(self) -> None:
        goal = _goal(
            rounds=[
                ExecutionRound(
                    round_number=1,
                    started_at=utc_now(),
                    gate_failure={
                        "command": "pytest -q backend/tests/unit",
                        "exit_code": 1,
                        "output_tail": "E   AssertionError: boom",
                    },
                )
            ]
        )

        text, audit_required = GoalService._round_request_text(goal, 2)

        assert audit_required is False
        assert "pytest -q backend/tests/unit" in text
        assert "AssertionError: boom" in text
        assert "质量门禁" in text

    def test_audit_round_keeps_gate_feedback(self) -> None:
        goal = _goal(
            rounds=[
                ExecutionRound(
                    round_number=1,
                    started_at=utc_now(),
                    gate_failure={
                        "command": "make lint",
                        "exit_code": 2,
                        "output_tail": "lineno 42",
                    },
                )
            ]
        )

        text, audit_required = GoalService._round_request_text(goal, 5)

        assert audit_required is True
        assert "make lint" in text
        assert "终态审计" in text

    def test_gate_attempt_streak(self) -> None:
        fp = gate_fingerprint("pytest -q")

        def _round(n: int, fingerprint: Optional[str]) -> ExecutionRound:
            return ExecutionRound(
                round_number=n,
                started_at=utc_now(),
                gate_failure=(
                    {"command": "pytest -q", "fingerprint": fingerprint}
                    if fingerprint
                    else None
                ),
            )

        rounds = [_round(1, fp), _round(2, fp), _round(3, fp)]
        assert GoalService._gate_attempt_streak(rounds, "pytest -q") == 3
        assert GoalService._gate_attempt_streak(rounds[:1], "pytest -q") == 1
        assert GoalService._gate_attempt_streak(rounds, "ruff check .") == 0
        # 中间夹一轮非门禁失败即断链
        mixed = [_round(1, fp), _round(2, None), _round(3, fp)]
        assert GoalService._gate_attempt_streak(mixed, "pytest -q") == 1


# ─── 服务接线 ─────────────────────────────────────────────────────────


class TestGateServiceWiring:
    @pytest.mark.asyncio()
    async def test_single_round_gate_failure_recorded(
        self, setup_test_db
    ) -> None:
        svc = _service()
        goal = await svc.create_goal(
            "gate",
            "desc",
            quality_gates=[
                {"command": "echo upstream-bad >&2; exit 5"}
            ],
        )

        outcome = await svc.run_single_round(goal.id)

        assert outcome == "continued"
        updated = svc.goal_repo.get(goal.id)
        assert updated is not None
        assert updated.status is GoalStatus.PAUSED
        assert updated.rounds
        gate_failure = updated.rounds[-1].gate_failure
        assert gate_failure is not None
        assert gate_failure["exit_code"] == 5
        assert "upstream-bad" in gate_failure["output_tail"]
        assert gate_failure["attempt"] == 1

    @pytest.mark.asyncio()
    async def test_gate_exhaustion_auto_blocks(self, setup_test_db) -> None:
        svc = _service()
        gate_cmd = "echo always-fail >&2; exit 1"
        goal = await svc.create_goal(
            "gate-exhaust",
            "desc",
            quality_gates=[{"command": gate_cmd, "max_attempts": 2}],
        )

        # 第 1 次失败
        assert await svc.run_single_round(goal.id) == "continued"
        # 第 2 次失败：连续同一门禁达 max_attempts → BLOCKED(gate-failed)
        assert await svc.run_single_round(goal.id) == "blocked"

        updated = svc.goal_repo.get(goal.id)
        assert updated is not None
        assert updated.status is GoalStatus.BLOCKED
        assert updated.status_reason is not None
        assert updated.status_reason["code"] == GoalReasonCode.GATE_FAILED

    @pytest.mark.asyncio()
    async def test_gates_pass_keeps_original_flow(self, setup_test_db) -> None:
        svc = _service()
        goal = await svc.create_goal(
            "gate-ok",
            "desc",
            quality_gates=[{"command": "true"}],
        )

        outcome = await svc.run_single_round(goal.id)

        assert outcome == "continued"
        updated = svc.goal_repo.get(goal.id)
        assert updated is not None
        assert updated.rounds
        assert updated.rounds[-1].gate_failure is None
