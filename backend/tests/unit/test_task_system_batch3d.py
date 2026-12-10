"""批次 3D 回归测试：G11–G15。

覆盖五条主线：

- **G11** 轮内心跳与崩溃结算：``heartbeat_open_rounds`` 刷账本心跳，
  ``settle_interrupted_rounds`` 按最后心跳（cap 封顶）结算中断轮并补
  ``autonomous_goals.rounds`` JSON（幂等）。
- **G12** usage_limited：仓库状态流转（RUNNING → USAGE_LIMITED → PENDING）、
  到期恢复扫描、同因失败熔断链在配额轮处断开。
- **G13** 加权里程碑：检查点权重聚合完成度、进度长期不动的提醒 sweep
  与 24h 去抖。
- **G14** fresh-context：每轮 prompt = 不可变目标 + 上一轮结构化交接，
  字段限长。
- **G15** 幂等回执：同 operationId 重放直接回放、同键异内容 409 三码、
  执行失败删除预占、async 版本语义一致。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Optional

import pytest

from backend.core.errors import LLMError, LLMErrorType
from backend.data.database import get_database
from backend.data.goal_repository import GoalRepository
from backend.domain.autonomous_goals import (
    Checkpoint,
    CheckpointType,
    ExecutionRound,
    Goal,
    GoalStatus,
)
from backend.services.autonomous_goal_scheduler import AutonomousGoalScheduler
from backend.services.checkpoint_manager import CheckpointManager
from backend.services.goal_operation_receipts import (
    MAX_OPERATION_ID_LENGTH,
    GoalOperationError,
    execute_with_receipt,
    execute_with_receipt_async,
    operation_fingerprint,
)
from backend.services.goal_service import (
    FRESH_CONTEXT_FIELD_LIMIT,
    GoalService,
)
from backend.utils.timezones import utc_now

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)  # noqa: UP017 — py3.10


def _make_goal(
    goal_id: str = "goal-3d",
    status: GoalStatus = GoalStatus.RUNNING,
    **kwargs,
) -> Goal:
    return Goal(
        id=goal_id,
        name="批次 3D 测试目标",
        description="验证 G11–G15",
        status=status,
        **kwargs,
    )


def _create_goal(repo: GoalRepository, **kwargs) -> Goal:
    return repo.create(_make_goal(**kwargs))


def _outbox_row(kind: str, ref_id: str) -> Optional[dict]:
    conn = get_database().get_connection()
    row = conn.execute(
        "SELECT * FROM notification_outbox WHERE id = ?",
        (f"notif_{kind}_{ref_id}",),
    ).fetchone()
    return dict(row) if row else None


# ── G11：轮内心跳与中断结算 ────────────────────────────────────────


class TestG11HeartbeatSettle:
    def test_heartbeat_open_rounds_marks_ledger(self) -> None:
        repo = GoalRepository()
        _create_goal(repo)
        repo.begin_execution_round("goal-3d", 1, utc_now() - timedelta(seconds=120))

        assert repo.heartbeat_open_rounds("goal-3d") == 1
        rows = repo.list_open_rounds("goal-3d")
        assert len(rows) == 1
        assert rows[0]["heartbeat_at"] is not None

    def test_settle_uses_heartbeat_and_backfills_rounds_json(self) -> None:
        repo = GoalRepository()
        _create_goal(repo)
        started = utc_now() - timedelta(seconds=120)
        repo.begin_execution_round("goal-3d", 1, started)
        repo.heartbeat_open_rounds("goal-3d")

        assert repo.settle_interrupted_rounds("goal-3d", 3600) == 1

        goal = repo.get("goal-3d")
        assert goal is not None
        assert len(goal.rounds) == 1
        settled = goal.rounds[0]
        assert settled.round_number == 1
        assert settled.completed_at is not None
        assert settled.completed_at <= started + timedelta(seconds=3600)
        assert "heartbeat settle" in (settled.error_message or "")
        assert goal.current_round == 1
        # 账本行已收口
        assert repo.list_open_rounds("goal-3d") == []
        # 幂等：重复结算不再补轮
        assert repo.settle_interrupted_rounds("goal-3d", 3600) == 0
        assert len(repo.get("goal-3d").rounds) == 1

    def test_settle_caps_activity_at_started_plus_cap(self) -> None:
        repo = GoalRepository()
        _create_goal(repo)
        started = utc_now() - timedelta(seconds=7200)
        repo.begin_execution_round("goal-3d", 1, started)
        # 心跳滞后（超过 cap）：结算必须封顶到 started + cap，而不是心跳时刻
        conn = repo.db.get_connection()
        conn.execute(
            "UPDATE goal_execution_rounds SET heartbeat_at = ? WHERE goal_id = ?",
            (
                (started + timedelta(seconds=9000)).isoformat(),
                "goal-3d",
            ),
        )
        conn.commit()

        repo.settle_interrupted_rounds("goal-3d", 3600)

        settled = repo.get("goal-3d").rounds[0]
        assert settled.completed_at == started + timedelta(seconds=3600)


# ── G12：usage_limited ────────────────────────────────────────────


class TestG12UsageLimited:
    def test_mark_and_restore_roundtrip(self) -> None:
        repo = GoalRepository()
        _create_goal(repo)
        recoverable = utc_now() - timedelta(seconds=1)

        assert (
            repo.mark_usage_limited("goal-3d", recoverable.isoformat(), "429 限流")
            is True
        )
        goal = repo.get("goal-3d")
        assert goal.status is GoalStatus.USAGE_LIMITED
        assert goal.recoverable_at is not None
        assert goal.status_reason == {"code": "usage-limited", "detail": "429 限流"}
        assert goal.revision == 2

        assert [g.id for g in repo.find_due_usage_limited()] == ["goal-3d"]
        assert repo.restore_usage_limited_to_pending("goal-3d") is True
        goal = repo.get("goal-3d")
        assert goal.status is GoalStatus.PENDING
        assert goal.recoverable_at is None
        assert goal.status_reason is None
        # 非 RUNNING 态不再接受写回
        assert (
            repo.mark_usage_limited("goal-3d", recoverable.isoformat(), "again")
            is False
        )

    def test_find_due_usage_limited_skips_future_recovery(self) -> None:
        repo = GoalRepository()
        _create_goal(repo)
        future = utc_now() + timedelta(minutes=5)
        repo.mark_usage_limited("goal-3d", future.isoformat(), "429 限流")

        assert repo.find_due_usage_limited() == []
        assert (
            repo.find_due_usage_limited(
                (future + timedelta(seconds=1)).isoformat()
            )[0].id
            == "goal-3d"
        )

    def test_apply_usage_limited_persists_and_notifies(self) -> None:
        repo = GoalRepository()
        _create_goal(repo)
        goal = repo.get("goal-3d")
        service = GoalService(goal_repository=repo)
        future = utc_now() + timedelta(minutes=5)
        round_result = ExecutionRound(
            round_number=1,
            started_at=utc_now(),
            completed_at=utc_now(),
            tasks_failed=1,
            error_message="429 Too Many Requests",
            usage_limited={"recoverable_at": future.isoformat()},
        )

        assert (
            service._apply_usage_limited(
                goal, round_result, expected_revision=goal.revision
            )
            is True
        )

        persisted = repo.get("goal-3d")
        assert persisted.status is GoalStatus.USAGE_LIMITED
        assert persisted.status_reason["code"] == "usage-limited"
        row = _outbox_row("goal", "goal-3d")
        assert row is not None
        assert "usage_limited" in row["payload"]

    def test_apply_usage_limited_discards_on_stale_revision(self) -> None:
        repo = GoalRepository()
        _create_goal(repo)
        goal = repo.get("goal-3d")
        service = GoalService(goal_repository=repo)
        round_result = ExecutionRound(
            round_number=1,
            started_at=utc_now(),
            usage_limited={"recoverable_at": utc_now().isoformat()},
        )

        assert (
            service._apply_usage_limited(goal, round_result, expected_revision=99)
            is False
        )
        assert repo.get("goal-3d").status is GoalStatus.RUNNING

    def test_service_restore_due_usage_limited(self) -> None:
        repo = GoalRepository()
        _create_goal(repo)
        service = GoalService(goal_repository=repo)
        future = utc_now() + timedelta(minutes=5)
        repo.mark_usage_limited("goal-3d", future.isoformat(), "429 限流")

        assert service.restore_due_usage_limited() == 0
        assert (
            service.restore_due_usage_limited(now=future + timedelta(seconds=1))
            == 1
        )
        assert repo.get("goal-3d").status is GoalStatus.PENDING

    def test_usage_recovery_seconds_clamped(self) -> None:
        default_err = LLMError(
            type=LLMErrorType.RATE_LIMITED, message="429", retry_after=None
        )
        assert GoalService._usage_recovery_seconds(default_err) == 3600.0
        tiny = LLMError(type=LLMErrorType.RATE_LIMITED, message="429", retry_after=1)
        assert GoalService._usage_recovery_seconds(tiny) == 60.0
        huge = LLMError(
            type=LLMErrorType.RATE_LIMITED, message="429", retry_after=10**9
        )
        assert GoalService._usage_recovery_seconds(huge) == 6 * 3600.0

    def test_repeated_error_streak_breaks_on_usage_limited(self) -> None:
        rounds = [
            ExecutionRound(
                round_number=1,
                started_at=_NOW,
                error_message="boom",
                tasks_failed=1,
            ),
            ExecutionRound(
                round_number=2,
                started_at=_NOW,
                error_message="boom",
                tasks_failed=1,
            ),
        ]
        assert GoalService._repeated_error_streak(rounds) == 2

        rounds.append(
            ExecutionRound(
                round_number=3,
                started_at=_NOW,
                error_message="boom",
                tasks_failed=1,
                usage_limited={
                    "recoverable_at": "2026-12-09T10:30:00+00:00"
                },
            )
        )
        # G12：配额轮不是任务失败原因，视为熔断链断点
        assert GoalService._repeated_error_streak(rounds) == 0

    def test_continuation_driver_stops_on_usage_limited(self) -> None:
        from backend.services.goal_continuation_driver import _STOP_OUTCOMES

        assert "usage_limited" in _STOP_OUTCOMES


# ── G13：加权里程碑与进度提醒 ──────────────────────────────────────


class TestG13WeightedProgress:
    def test_weighted_aggregation(self, tmp_path) -> None:
        present = tmp_path / "present.txt"
        present.write_text("ok", encoding="utf-8")
        checkpoints = [
            Checkpoint(
                id="cp-heavy",
                type=CheckpointType.FILE,
                description="存在（权重 3）",
                file_path=str(present),
                weight=3.0,
            ),
            Checkpoint(
                id="cp-light",
                type=CheckpointType.FILE,
                description="缺失（权重 1）",
                file_path=str(tmp_path / "missing.txt"),
                weight=1.0,
            ),
        ]

        report = asyncio.run(CheckpointManager().verify_all(checkpoints))

        assert report.passed == 1
        assert report.failed == 1
        assert report.progress_percentage == pytest.approx(75.0)

    def test_invalid_weight_falls_back_to_equal_weight(self, tmp_path) -> None:
        present = tmp_path / "present.txt"
        present.write_text("ok", encoding="utf-8")
        checkpoints = [
            Checkpoint(
                id="cp-nan",
                type=CheckpointType.FILE,
                description="存在（NaN 权重按 1.0）",
                file_path=str(present),
                weight=float("nan"),
            ),
            Checkpoint(
                id="cp-missing",
                type=CheckpointType.FILE,
                description="缺失",
                file_path=str(tmp_path / "missing.txt"),
            ),
        ]

        report = asyncio.run(CheckpointManager().verify_all(checkpoints))

        assert report.progress_percentage == pytest.approx(50.0)

    def test_checkpoint_weight_roundtrip_normalizes(self) -> None:
        checkpoint = Checkpoint(
            id="cp",
            type=CheckpointType.CUSTOM,
            description="权重往返",
            weight=2.5,
        )
        assert Checkpoint.from_dict(checkpoint.to_dict()).weight == 2.5

        for invalid in (0, -1, float("inf"), float("nan"), "bad"):
            data = checkpoint.to_dict()
            data["weight"] = invalid
            assert Checkpoint.from_dict(data).weight == 1.0


class TestG13ProgressReminder:
    def _scheduler(self) -> AutonomousGoalScheduler:
        return AutonomousGoalScheduler(goal_service=GoalService())

    def test_stale_goal_reminded_once_then_debounced(self) -> None:
        repo = GoalRepository()
        _create_goal(repo)
        scheduler = self._scheduler()

        assert scheduler._sweep_stale_progress_reminders() == 1
        goal = repo.get("goal-3d")
        assert goal.progress_reminded_at is not None
        row = _outbox_row("goal_progress", "goal-3d")
        assert row is not None
        assert "progress_stalled" in row["payload"]
        # 24h 去抖：紧接着再扫不重复提醒
        assert scheduler._sweep_stale_progress_reminders() == 0

    def test_recent_progress_not_reminded(self) -> None:
        repo = GoalRepository()
        _create_goal(repo)
        repo.touch_progress("goal-3d")

        assert self._scheduler()._sweep_stale_progress_reminders() == 0
        assert repo.get("goal-3d").progress_reminded_at is None

    def test_non_running_goal_not_reminded(self) -> None:
        repo = GoalRepository()
        _create_goal(repo, status=GoalStatus.PAUSED)

        assert self._scheduler()._sweep_stale_progress_reminders() == 0


# ── G14：fresh-context ────────────────────────────────────────────


class TestG14FreshContext:
    def test_fresh_context_persists(self) -> None:
        repo = GoalRepository()
        _create_goal(repo, fresh_context=True)

        assert repo.get("goal-3d").fresh_context is True

    def test_fresh_context_text_first_round(self) -> None:
        goal = _make_goal(
            fresh_context=True,
            checkpoints=[
                Checkpoint(
                    id="cp-1",
                    type=CheckpointType.CUSTOM,
                    description="测试全绿",
                )
            ],
        )

        text = GoalService._fresh_context_text(goal)

        assert text.startswith("# 不可变目标")
        assert "名称：批次 3D 测试目标" in text
        assert "描述：验证 G11–G15" in text
        assert "待达成检查点：" in text
        assert "- 测试全绿" in text
        assert "首轮执行" in text
        assert "不要假设任何更早会话的上下文" in text

    def test_fresh_context_handoff_from_last_round(self) -> None:
        goal = _make_goal(fresh_context=True)
        goal.rounds.append(
            ExecutionRound(
                round_number=1,
                started_at=_NOW,
                completed_at=_NOW,
                tasks_executed=3,
                tasks_succeeded=2,
                tasks_failed=1,
                error_message="部分任务失败",
                next_action="补跑失败任务",
                verifier_verdict="incomplete",
                verifier_confidence=0.7,
            )
        )

        text = GoalService._fresh_context_text(goal)

        assert "状态：progressed" in text
        assert "摘要：部分任务失败" in text
        assert "证据：上一轮执行 3 个子任务，成功 2，失败 1。" in text
        assert "复核：verifier 判定 incomplete（置信度 0.70）。" in text
        assert "下一步：补跑失败任务" in text

    def test_fresh_context_usage_limited_round_status(self) -> None:
        goal = _make_goal(fresh_context=True)
        goal.rounds.append(
            ExecutionRound(
                round_number=1,
                started_at=_NOW,
                usage_limited={"recoverable_at": _NOW.isoformat()},
            )
        )

        assert "状态：usage_limited" in GoalService._fresh_context_text(goal)

    def test_fresh_context_truncates_long_handoff(self) -> None:
        goal = _make_goal(fresh_context=True)
        goal.rounds.append(
            ExecutionRound(
                round_number=1,
                started_at=_NOW,
                tasks_succeeded=1,
                next_action="x" * (FRESH_CONTEXT_FIELD_LIMIT + 50),
            )
        )

        text = GoalService._fresh_context_text(goal)
        line = next(
            ln for ln in text.splitlines() if ln.startswith("下一步：")
        )
        assert line.endswith("…")
        assert len(line) <= len("下一步：") + FRESH_CONTEXT_FIELD_LIMIT + 1

    def test_round_request_text_uses_fresh_context_when_enabled(self) -> None:
        fresh_goal = _make_goal(fresh_context=True)
        text, audit_required = GoalService._round_request_text(fresh_goal, 1)
        assert text.startswith("# 不可变目标")
        assert audit_required is False

        legacy_goal = _make_goal(fresh_context=False)
        legacy_text, _ = GoalService._round_request_text(legacy_goal, 1)
        assert legacy_text == "验证 G11–G15"


# ── G15：幂等回执 ────────────────────────────────────────────────


class TestG15OperationReceipts:
    def test_passthrough_without_operation_id(self) -> None:
        repo = GoalRepository()
        calls = {"n": 0}

        def executor():
            calls["n"] += 1
            return {"ok": True}

        assert execute_with_receipt(repo, None, None, "create", {}, executor) == {
            "ok": True
        }
        assert execute_with_receipt(repo, "   ", None, "create", {}, executor) == {
            "ok": True
        }
        assert calls["n"] == 2
        assert (
            get_database()
            .get_connection()
            .execute("SELECT COUNT(*) AS c FROM goal_operation_receipts")
            .fetchone()["c"]
            == 0
        )

    def test_replay_returns_stored_result_without_reexecuting(self) -> None:
        repo = GoalRepository()
        calls = {"n": 0}

        def executor():
            calls["n"] += 1
            return {"ok": True, "goal_id": "goal-new"}

        first = execute_with_receipt(
            repo, "op-1", None, "create", {"name": "x"}, executor
        )
        second = execute_with_receipt(
            repo, "op-1", None, "create", {"name": "x"}, executor
        )

        assert first == {"ok": True, "goal_id": "goal-new"}
        assert second == first
        assert calls["n"] == 1

    def test_conflict_on_different_payload(self) -> None:
        repo = GoalRepository()
        execute_with_receipt(repo, "op-2", "goal-3d", "pause", {"a": 1}, lambda: {})

        with pytest.raises(GoalOperationError) as exc:
            execute_with_receipt(
                repo, "op-2", "goal-3d", "pause", {"a": 2}, lambda: {}
            )
        assert exc.value.code == "operation-conflict"

    def test_rebound_on_other_goal(self) -> None:
        repo = GoalRepository()
        execute_with_receipt(repo, "op-3", "goal-a", "pause", {}, lambda: {})

        with pytest.raises(GoalOperationError) as exc:
            execute_with_receipt(repo, "op-3", "goal-b", "pause", {}, lambda: {})
        assert exc.value.code == "goal-rebound"

    def test_in_progress_when_receipt_not_filled(self) -> None:
        repo = GoalRepository()
        payload = {"status": "paused"}
        fingerprint = operation_fingerprint("pause", "goal-3d", payload)
        repo.claim_operation_receipt(
            "op-4", "goal-3d", "pause", fingerprint, utc_now().isoformat()
        )

        with pytest.raises(GoalOperationError) as exc:
            execute_with_receipt(
                repo, "op-4", "goal-3d", "pause", payload, lambda: {}
            )
        assert exc.value.code == "operation-in-progress"

    def test_invalid_operation_id_rejected(self) -> None:
        repo = GoalRepository()
        with pytest.raises(GoalOperationError) as exc:
            execute_with_receipt(
                repo,
                "x" * (MAX_OPERATION_ID_LENGTH + 1),
                None,
                "create",
                {},
                lambda: {},
            )
        assert exc.value.code == "operation-invalid"

    def test_executor_failure_deletes_reservation(self) -> None:
        repo = GoalRepository()
        attempts = {"n": 0}

        def flaky():
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("boom")
            return {"ok": True}

        with pytest.raises(RuntimeError):
            execute_with_receipt(repo, "op-5", None, "create", {"x": 1}, flaky)
        assert repo.get_operation_receipt("op-5") is None

        assert execute_with_receipt(
            repo, "op-5", None, "create", {"x": 1}, flaky
        ) == {"ok": True}
        assert attempts["n"] == 2

    def test_prune_removes_expired_receipts(self) -> None:
        repo = GoalRepository()
        old_issued = (utc_now() - timedelta(hours=25)).isoformat()
        repo.claim_operation_receipt("op-old", None, "create", "fp", old_issued)
        repo.complete_operation_receipt("op-old", None, '{"ok": true}')

        execute_with_receipt(repo, "op-new", None, "create", {}, lambda: {"ok": 1})

        assert repo.get_operation_receipt("op-old") is None
        assert repo.get_operation_receipt("op-new") is not None

    def test_async_receipt_replay(self) -> None:
        repo = GoalRepository()
        calls = {"n": 0}

        async def executor():
            calls["n"] += 1
            return {"ok": True}

        first = asyncio.run(
            execute_with_receipt_async(
                repo, "op-6", None, "create", {"name": "x"}, executor
            )
        )
        second = asyncio.run(
            execute_with_receipt_async(
                repo, "op-6", None, "create", {"name": "x"}, executor
            )
        )

        assert first == second == {"ok": True}
        assert calls["n"] == 1

    def test_fingerprint_is_deterministic_across_key_order(self) -> None:
        """指纹对等价 payload（键序不同）稳定。"""
        assert operation_fingerprint(
            "update", "g1", {"a": 1, "b": 2}
        ) == operation_fingerprint("update", "g1", {"b": 2, "a": 1})
