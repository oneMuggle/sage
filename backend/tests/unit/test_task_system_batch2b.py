"""批次 2B 回归测试。

覆盖四条主线：

- **J6** 完成通知去重：``JobRegistry.claim_notification`` 同一作业只送达一次，
  并通过 ``BackgroundJobRepository.mark_notified`` 持久化。
- **J7** Stop 级联抑制：``on_owner_disposed`` 之后 owner 进入 15s 抑制窗口，
  窗口内完成通知不再弹出；闲时任务随会话删除级联取消。
- **G6/G7** 目标侧熔断：重复回复指纹、缺口指纹、verifier 失效 fail-closed，
  长轮 ``_execute_loop`` 与续跑 ``run_single_round`` 共用同一判据。
- **G10** 目标计划版本：``record_plan_revision`` / ``list_plan_revisions``
  往返，以及 ``GET /api/v1/goals/{goal_id}/plan/revisions`` 端点。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

import pytest

from backend.data.background_job_repository import BackgroundJobRepository
from backend.data.database import get_database
from backend.data.goal_repository import GoalRepository
from backend.data.off_peak_repository import OffPeakRepository
from backend.domain.autonomous_goals import (
    ExecutionRound,
    Goal,
    GoalReasonCode,
    GoalStatus,
)
from backend.domain.execution_conditions import IdleLevel
from backend.domain.job import JobKind, JobSpec
from backend.domain.off_peak import OffPeakStatus
from backend.services.checkpoint_manager import CheckpointReport, VerificationResult
from backend.services.goal_service import GoalService
from backend.services.goal_verifier import VerifierVerdict
from backend.services.job_registry import JobRegistry
from backend.services.off_peak_service import OffPeakService

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)  # noqa: UP017 — py3.10


# ── 测试桩辅助 ─────────────────────────────────────────────────────


def _make_report(
    passed_ids: tuple = (),
    failed_ids: tuple = (),
) -> CheckpointReport:
    results = [
        VerificationResult(
            checkpoint_id=cid,
            passed=True,
            actual_value="ok",
            expected_value="ok",
        )
        for cid in passed_ids
    ] + [
        VerificationResult(
            checkpoint_id=cid,
            passed=False,
            actual_value="",
            expected_value="ok",
        )
        for cid in failed_ids
    ]
    total = len(results)
    passed = len(passed_ids)
    return CheckpointReport(
        total=total,
        passed=passed,
        failed=total - passed,
        pending=0,
        results=results,
        progress_percentage=(passed / total * 100.0) if total else 0.0,
    )


def _make_goal(goal_id: str = "goal-2b") -> Goal:
    return Goal(
        id=goal_id,
        name="批次 2B 测试目标",
        description="验证熔断与计划版本",
        status=GoalStatus.RUNNING,
    )


def _round(
    round_number: int,
    *,
    reply_fingerprint: Optional[str] = None,
    tool_activity: bool = True,
    verifier_source: Optional[str] = None,
    gap_fingerprint: Optional[str] = None,
) -> ExecutionRound:
    return ExecutionRound(
        round_number=round_number,
        started_at=_NOW,
        reply_fingerprint=reply_fingerprint,
        tool_activity=tool_activity,
        verifier_source=verifier_source,
        gap_fingerprint=gap_fingerprint,
    )


# ── J6：完成通知去重 ───────────────────────────────────────────────


class TestNotificationDedup:
    def _registry(self) -> JobRegistry:
        return JobRegistry(repository=BackgroundJobRepository())

    def test_first_claim_grants_second_is_denied(self) -> None:
        registry = self._registry()
        job_id = registry.register(
            JobSpec(kind=JobKind.AGENT, label="a", owner_session_id="s1")
        )

        assert registry.claim_notification(job_id) is True
        assert registry.claim_notification(job_id) is False

    def test_claim_persists_notified_flag(self, setup_test_db: Any) -> None:
        registry = self._registry()
        job_id = registry.register(
            JobSpec(kind=JobKind.AGENT, label="a", owner_session_id="s1")
        )

        registry.claim_notification(job_id)

        row = BackgroundJobRepository().get(job_id)
        assert row is not None
        assert int(row["notified"]) == 1

    def test_suppressed_owner_blocks_notification(self) -> None:
        registry = self._registry()
        job_id = registry.register(
            JobSpec(kind=JobKind.AGENT, label="a", owner_session_id="s1")
        )

        registry.suppress_owner("s1", seconds=15.0)

        assert registry.claim_notification(job_id) is False
        # 抑制只压投递，不算"已通知"：窗口过后仍可送达一次。
        registry.suppress_owner("s1", seconds=0.0)
        assert registry.claim_notification(job_id) is True

    def test_suppression_expires(self) -> None:
        registry = self._registry()
        registry.suppress_owner("s1", seconds=0.0)
        assert registry.is_owner_suppressed("s1") is False

    def test_unknown_owner_is_not_suppressed(self) -> None:
        registry = self._registry()
        assert registry.is_owner_suppressed("nobody") is False


# ── J7：Stop 级联与抑制窗口 ───────────────────────────────────────


class TestStopCascade:
    def test_owner_disposed_opens_suppression_window(self) -> None:
        registry = JobRegistry(repository=BackgroundJobRepository())
        registry.register(
            JobSpec(kind=JobKind.AGENT, label="a", owner_session_id="s1")
        )

        registry.on_owner_disposed("s1")

        assert registry.is_owner_suppressed("s1") is True

    def test_disposed_owner_job_notification_is_blocked(self) -> None:
        registry = JobRegistry(repository=BackgroundJobRepository())
        job_id = registry.register(
            JobSpec(kind=JobKind.AGENT, label="a", owner_session_id="s1")
        )

        registry.on_owner_disposed("s1")

        assert registry.claim_notification(job_id) is False

    def test_prune_terminal_releases_dedup_entry(self) -> None:
        registry = JobRegistry(repository=BackgroundJobRepository())
        job_id = registry.register(
            JobSpec(kind=JobKind.AGENT, label="a", owner_session_id="s1")
        )
        registry.claim_notification(job_id)
        registry.complete(job_id, "done")
        # 终态作业需要 ended_at 才能被 TTL 回收，这里直接置为过期时间点。
        registry._jobs[job_id]["ended_at"] = 0.0  # noqa: SLF001

        registry.prune_terminal(ttl_seconds=0)

        assert job_id not in registry._notified  # noqa: SLF001


# ── J8：闲时任务登记进作业视图 ─────────────────────────────────────


class TestOffPeakJobRegistration:
    def test_register_creates_off_peak_job(self) -> None:
        service = OffPeakService(repo=OffPeakRepository())
        task = service.create_task("sess-j8", "整理资料", "p", IdleLevel.SHORT)

        job_id, registry = service._register_off_peak_job(task)  # noqa: SLF001

        assert job_id is not None
        assert registry is not None
        snapshot = registry.get(job_id)
        assert snapshot is not None
        assert snapshot.kind is JobKind.OFF_PEAK
        assert snapshot.owner_session_id == "sess-j8"

    def test_settle_completed_marks_job_completed(self) -> None:
        service = OffPeakService(repo=OffPeakRepository())
        service.create_task("sess-j8", "整理资料", "p", IdleLevel.SHORT)
        # mark_completed 只对 running 行生效，先 claim 成运行态。
        task = service.repo.claim_due(IdleLevel.SHORT, limit=1)[0]
        job_id, registry = service._register_off_peak_job(task)  # noqa: SLF001
        service.repo.mark_completed(task.task_id, "sess-j8")

        service._settle_off_peak_job(  # noqa: SLF001
            job_id, registry, task, cancelled=False
        )

        snapshot = registry.get(job_id)
        assert snapshot is not None
        assert snapshot.status.value == "completed"

    def test_settle_cancelled_marks_job_killed(self) -> None:
        service = OffPeakService(repo=OffPeakRepository())
        task = service.create_task("sess-j8", "整理资料", "p", IdleLevel.SHORT)
        job_id, registry = service._register_off_peak_job(task)  # noqa: SLF001

        service._settle_off_peak_job(  # noqa: SLF001
            job_id, registry, task, cancelled=True
        )

        snapshot = registry.get(job_id)
        assert snapshot is not None
        assert snapshot.status.value == "killed"

    def test_cancel_session_tasks_cascades_queued(self) -> None:
        service = OffPeakService(repo=OffPeakRepository())
        task = service.create_task("sess-j7", "长任务", "p", IdleLevel.DEEP)
        other = service.create_task("sess-other", "别人的任务", "p", IdleLevel.DEEP)

        cancelled = service.cancel_session_tasks("sess-j7")

        assert cancelled >= 1
        assert service.repo.get(task.task_id).status is OffPeakStatus.CANCELLED
        assert service.repo.get(other.task_id).status is OffPeakStatus.QUEUED


# ── G6：重复回复 / 无工具动作熔断 ──────────────────────────────────


class TestReplyFingerprint:
    def test_task_id_is_excluded_from_fingerprint(self) -> None:
        first = GoalService._reply_fingerprint(  # noqa: SLF001
            [{"task_id": "t-1", "status": "success", "output": "同样的回答"}]
        )
        second = GoalService._reply_fingerprint(  # noqa: SLF001
            [{"task_id": "t-2", "status": "success", "output": "同样的回答"}]
        )
        assert first == second

    def test_different_output_yields_different_fingerprint(self) -> None:
        first = GoalService._reply_fingerprint(  # noqa: SLF001
            [{"task_id": "t-1", "status": "success", "output": "回答 A"}]
        )
        second = GoalService._reply_fingerprint(  # noqa: SLF001
            [{"task_id": "t-1", "status": "success", "output": "回答 B"}]
        )
        assert first != second

    def test_empty_result_has_no_fingerprint(self) -> None:
        assert GoalService._reply_fingerprint([]) is None  # noqa: SLF001

    def test_error_field_used_when_output_missing(self) -> None:
        fingerprint = GoalService._reply_fingerprint(  # noqa: SLF001
            [{"task_id": "t-1", "status": "failed", "error": "boom"}]
        )
        assert fingerprint is not None


class TestRoundBreaker:
    def _service(self) -> GoalService:
        return GoalService(goal_repository=GoalRepository())

    def test_repeated_reply_blocks_goal(self) -> None:
        service = self._service()
        goal = _make_goal()
        for index in range(3):
            goal.rounds.append(_round(index + 1, reply_fingerprint="fp-same"))

        breaker = service._round_breaker_reason(  # noqa: SLF001
            goal, _make_report(failed_ids=("cp-1",))
        )

        assert breaker is not None
        code, detail = breaker
        assert code == GoalReasonCode.NO_PROGRESS
        assert "重复" in detail

    def test_no_tool_activity_blocks_goal(self) -> None:
        service = self._service()
        goal = _make_goal()
        for index in range(3):
            goal.rounds.append(
                _round(index + 1, reply_fingerprint=None, tool_activity=False)
            )

        breaker = service._round_breaker_reason(  # noqa: SLF001
            goal, _make_report(failed_ids=("cp-1",))
        )

        assert breaker is not None
        code, detail = breaker
        assert code == GoalReasonCode.NO_PROGRESS
        assert "工具动作" in detail

    def test_healthy_goal_has_no_breaker(self) -> None:
        service = self._service()
        goal = _make_goal()
        goal.rounds.append(_round(1, reply_fingerprint="fp-1"))
        goal.rounds.append(_round(2, reply_fingerprint="fp-2"))

        breaker = service._round_breaker_reason(  # noqa: SLF001
            goal, _make_report(failed_ids=("cp-1",))
        )

        assert breaker is None

    def test_counters_are_not_summed(self) -> None:
        """重复回复 2 轮 + 无工具动作 2 轮 = 4 轮，仍不该熔断（阈值各自独立）。"""
        service = self._service()
        goal = _make_goal()
        goal.rounds.append(
            _round(1, reply_fingerprint=None, tool_activity=True)
        )
        goal.rounds.append(
            _round(2, reply_fingerprint=None, tool_activity=True)
        )
        goal.rounds.append(
            _round(3, reply_fingerprint="fp-same", tool_activity=False)
        )
        goal.rounds.append(
            _round(4, reply_fingerprint="fp-same", tool_activity=False)
        )

        breaker = service._round_breaker_reason(  # noqa: SLF001
            goal, _make_report(failed_ids=("cp-1",))
        )

        assert breaker is None


# ── G7：缺口指纹与 verifier 生命周期 ──────────────────────────────


class TestGapFingerprint:
    def test_fingerprint_is_deterministic(self) -> None:
        first = GoalService._checkpoint_gap_fingerprint(  # noqa: SLF001
            _make_report(failed_ids=("cp-2", "cp-1"))
        )
        second = GoalService._checkpoint_gap_fingerprint(  # noqa: SLF001
            _make_report(failed_ids=("cp-1", "cp-2"))
        )
        assert first == second
        assert first is not None

    def test_different_gap_yields_different_fingerprint(self) -> None:
        first = GoalService._checkpoint_gap_fingerprint(  # noqa: SLF001
            _make_report(failed_ids=("cp-1",))
        )
        second = GoalService._checkpoint_gap_fingerprint(  # noqa: SLF001
            _make_report(failed_ids=("cp-2",))
        )
        assert first != second

    def test_all_passed_has_no_gap(self) -> None:
        fingerprint = GoalService._checkpoint_gap_fingerprint(  # noqa: SLF001
            _make_report(passed_ids=("cp-1",))
        )
        assert fingerprint is None

    def test_repeated_gap_blocks_goal(self) -> None:
        service = GoalService(goal_repository=GoalRepository())
        goal = _make_goal()
        fingerprint = GoalService._checkpoint_gap_fingerprint(  # noqa: SLF001
            _make_report(failed_ids=("cp-1",))
        )
        for index in range(3):
            goal.rounds.append(_round(index + 1, gap_fingerprint=fingerprint))

        breaker = service._round_breaker_reason(  # noqa: SLF001
            goal, _make_report(failed_ids=("cp-1",))
        )

        assert breaker is not None
        code, detail = breaker
        assert code == GoalReasonCode.VERIFIER_IMPOSSIBLE
        assert "缺口" in detail

    def test_changing_gap_does_not_trip_breaker(self) -> None:
        service = GoalService(goal_repository=GoalRepository())
        goal = _make_goal()
        goal.rounds.append(_round(1, gap_fingerprint="fp-a"))
        goal.rounds.append(_round(2, gap_fingerprint="fp-b"))
        goal.rounds.append(_round(3, gap_fingerprint="fp-c"))

        breaker = service._round_breaker_reason(  # noqa: SLF001
            goal, _make_report(failed_ids=("cp-1",))
        )

        assert breaker is None


class TestVerifierLifecycle:
    def test_verifier_failure_streak_blocks_fail_closed(self) -> None:
        service = GoalService(goal_repository=GoalRepository())
        goal = _make_goal()
        for index in range(3):
            goal.rounds.append(_round(index + 1, verifier_source="failed"))

        breaker = service._round_breaker_reason(  # noqa: SLF001
            goal, _make_report(failed_ids=("cp-1",))
        )

        assert breaker is not None
        code, detail = breaker
        assert code == GoalReasonCode.VERIFIER_IMPOSSIBLE
        assert "fail-closed" in detail

    def test_non_failed_verdict_breaks_failure_streak(self) -> None:
        service = GoalService(goal_repository=GoalRepository())
        goal = _make_goal()
        goal.rounds.append(_round(1, verifier_source="failed"))
        goal.rounds.append(_round(2, verifier_source="failed"))
        goal.rounds.append(_round(3, verifier_source="llm"))

        breaker = service._round_breaker_reason(  # noqa: SLF001
            goal, _make_report(failed_ids=("cp-1",))
        )

        assert breaker is None

    def test_rounds_without_verifier_do_not_break_streak(self) -> None:
        service = GoalService(goal_repository=GoalRepository())
        goal = _make_goal()
        goal.rounds.append(_round(1, verifier_source="failed"))
        goal.rounds.append(_round(2, verifier_source=None))
        goal.rounds.append(_round(3, verifier_source="failed"))
        goal.rounds.append(_round(4, verifier_source="failed"))

        breaker = service._round_breaker_reason(  # noqa: SLF001
            goal, _make_report(failed_ids=("cp-1",))
        )

        assert breaker is not None
        assert breaker[0] == GoalReasonCode.VERIFIER_IMPOSSIBLE

    def test_mark_verifier_failed_writes_lifecycle(self) -> None:
        goal = _make_goal()
        goal.rounds.append(_round(1))

        GoalService._mark_verifier_failed(goal)  # noqa: SLF001

        last = goal.rounds[-1]
        assert last.verifier_source == "failed"
        assert last.verifier_verdict == "failed"
        assert last.next_action is None

    def test_record_verdict_writes_next_action(self) -> None:
        service = GoalService(goal_repository=GoalRepository())
        goal = _make_goal()
        goal.rounds.append(_round(1))

        service._record_verdict(  # noqa: SLF001
            goal,
            VerifierVerdict(
                is_complete=False,
                confidence=0.8,
                reasoning="证据不足",
                blocked_checks=["cp-3"],
                source="llm",
            ),
        )

        last = goal.rounds[-1]
        assert last.verifier_source == "llm"
        assert last.verifier_confidence == 0.8
        assert last.verifier_verdict == "not_met"
        assert last.next_action == "补充证据：cp-3"

    def test_record_verdict_keeps_checkpoint_gap_fingerprint(self) -> None:
        """检查点指纹更确定，不允许 verifier 缺口覆盖。"""
        service = GoalService(goal_repository=GoalRepository())
        goal = _make_goal()
        goal.rounds.append(_round(1, gap_fingerprint="cp-fingerprint"))

        service._record_verdict(  # noqa: SLF001
            goal,
            VerifierVerdict(
                is_complete=False,
                confidence=0.8,
                reasoning="差一个检查点",
                blocked_checks=["cp-3"],
                source="llm",
            ),
        )

        assert goal.rounds[-1].gap_fingerprint == "cp-fingerprint"

    def test_record_verdict_fills_gap_when_checkpoint_gap_missing(self) -> None:
        service = GoalService(goal_repository=GoalRepository())
        goal = _make_goal()
        goal.rounds.append(_round(1))

        service._record_verdict(  # noqa: SLF001
            goal,
            VerifierVerdict(
                is_complete=False,
                confidence=0.8,
                reasoning="差一个检查点",
                blocked_checks=["cp-3"],
                source="llm",
            ),
        )

        assert goal.rounds[-1].gap_fingerprint is not None

    def test_next_action_for_failed_verdict_is_none(self) -> None:
        assert (
            GoalService._verifier_next_action(  # noqa: SLF001
                VerifierVerdict(is_complete=False, source="failed")
            )
            is None
        )

    def test_next_action_for_complete_verdict(self) -> None:
        assert (
            GoalService._verifier_next_action(  # noqa: SLF001
                VerifierVerdict(is_complete=True, source="llm")
            )
            == "确认完成"
        )


# ── G10：目标计划版本 ──────────────────────────────────────────────


class TestPlanRevisions:
    def test_record_and_list_roundtrip(self, setup_test_db: Any) -> None:
        repo = GoalRepository()
        repo.create(_make_goal("goal-plan"))

        first = repo.record_plan_revision(
            "goal-plan", [{"step": "读代码"}], reason="初版计划"
        )
        second = repo.record_plan_revision(
            "goal-plan", [{"step": "写代码"}], reason="修订"
        )

        assert first == 1
        assert second == 2

        rows = repo.list_plan_revisions("goal-plan")
        assert len(rows) == 2
        # 按 revision 倒序返回。
        assert rows[0]["revision"] == 2
        assert rows[0]["plan"] == [{"step": "写代码"}]
        assert rows[0]["reason"] == "修订"
        assert rows[1]["revision"] == 1
        assert rows[1]["plan"] == [{"step": "读代码"}]

    def test_list_respects_limit(self, setup_test_db: Any) -> None:
        repo = GoalRepository()
        repo.create(_make_goal("goal-plan-limit"))
        for index in range(3):
            repo.record_plan_revision(
                "goal-plan-limit", [{"step": f"s{index}"}]
            )

        rows = repo.list_plan_revisions("goal-plan-limit", limit=2)

        assert len(rows) == 2
        assert rows[0]["revision"] == 3

    def test_plan_revisions_table_exists(self, setup_test_db: Any) -> None:
        conn = get_database().get_connection()
        row = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name='goal_plan_revisions'"
        ).fetchone()
        assert row is not None

    def test_round_table_has_verifier_columns(self, setup_test_db: Any) -> None:
        conn = get_database().get_connection()
        columns = {
            r["name"]
            for r in conn.execute("PRAGMA table_info(goal_execution_rounds)")
        }
        assert {
            "verifier_source",
            "verifier_confidence",
            "verifier_verdict",
            "next_action",
            "gap_fingerprint",
        } <= columns


class TestPlanRevisionsEndpoint:
    @pytest.mark.asyncio()
    async def test_returns_revisions(self, client: Any, monkeypatch: Any) -> None:
        from backend.api import autonomous_goals_router as router_mod

        repo = GoalRepository()
        repo.create(_make_goal("goal-rev"))
        repo.record_plan_revision("goal-rev", [{"step": "a"}], reason="初版")

        service = GoalService(goal_repository=repo)
        monkeypatch.setattr(router_mod, "_get_goal_service", lambda: service)

        resp = await client.get("/api/v1/goals/goal-rev/plan/revisions")

        assert resp.status_code == 200
        body = resp.json()
        assert body["goal_id"] == "goal-rev"
        assert body["count"] == 1
        assert body["revisions"][0]["revision"] == 1
        assert body["revisions"][0]["plan"] == [{"step": "a"}]

    @pytest.mark.asyncio()
    async def test_unknown_goal_returns_404(
        self, client: Any, monkeypatch: Any
    ) -> None:
        from backend.api import autonomous_goals_router as router_mod

        service = GoalService(goal_repository=GoalRepository())
        monkeypatch.setattr(router_mod, "_get_goal_service", lambda: service)

        resp = await client.get("/api/v1/goals/nope/plan/revisions")

        assert resp.status_code == 404
