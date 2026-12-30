# ruff: noqa: UP006, UP007, UP035, UP017, DTZ001, DTZ003 — release/win7 Python 3.8 兼容 + 测试合成时间
"""Goal 生命周期 P3 单测：G19 事件触发条件 / G21 收件箱与崩溃对账 / G22 handoff 强化。"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from backend.data.goal_repository import GoalRepository
from backend.domain.autonomous_goals import (
    Checkpoint,
    CheckpointType,
    ExecutionBudget,
    ExecutionRound,
    Goal,
    GoalStatus,
)
from backend.domain.execution_conditions import (
    ConditionType,
    file_condition,
    task_condition,
)
from backend.services.condition_evaluator import ConditionEvaluator
from backend.services.goal_inbox import build_goal_inbox
from backend.services.goal_service import GoalService
from backend.services.time_window_manager import TimeWindowManager
from backend.utils.timezones import utc_now

pytestmark = pytest.mark.unit

#: 测试用固定"当前时间"（UTC）。
_NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def _mk_goal(goal_id: str = "goal-p3", **kwargs: Any) -> Goal:
    defaults: Dict[str, Any] = {
        "id": goal_id,
        "name": f"目标-{goal_id}",
        "description": "P3 测试目标",
    }
    defaults.update(kwargs)
    return Goal(**defaults)


class _IdleStub:
    def get_idle_minutes(self) -> float:
        return 30.0

    def get_idle_level(self) -> str:
        return "deep"


class _TaskRepoStub:
    def __init__(
        self,
        row: Optional[Dict[str, Any]] = None,
        exc: Optional[Exception] = None,
    ) -> None:
        self._row = row
        self._exc = exc

    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        if self._exc is not None:
            raise self._exc
        return self._row


def _evaluator(task_repository: Any = None) -> ConditionEvaluator:
    return ConditionEvaluator(
        idle_detector=_IdleStub(),
        time_window_manager=TimeWindowManager(),
        task_repository=task_repository,
    )


# ── G19：事件触发条件（file / task） ────────────────────────────────


class TestG19EventConditions:
    def test_condition_builders(self) -> None:
        cond = file_condition(
            "/tmp/out.log", mode="modified_within", within_minutes=30
        )
        assert cond.type == ConditionType.FILE
        assert cond.params == {
            "path": "/tmp/out.log",
            "mode": "modified_within",
            "within_minutes": 30,
        }
        task = task_condition("task-1", within_minutes=60)
        assert task.type == ConditionType.TASK
        assert task.params == {"task_id": "task-1", "within_minutes": 60}

    def test_file_exists_mode(self, tmp_path: Path) -> None:
        evaluator = _evaluator()
        target = tmp_path / "result.csv"
        cond = file_condition(str(target))
        assert evaluator.evaluate(cond) is False
        target.write_text("a,b", encoding="utf-8")
        assert evaluator.evaluate(cond) is True

    def test_file_modified_within_window(self, tmp_path: Path) -> None:
        evaluator = _evaluator()
        target = tmp_path / "fresh.log"
        target.write_text("x", encoding="utf-8")
        cond = file_condition(
            str(target), mode="modified_within", within_minutes=5
        )
        # 按固定 _NOW 显式设定 mtime，避免依赖真实时钟
        fresh_ts = _NOW.timestamp() - 60
        os.utime(target, (fresh_ts, fresh_ts))
        assert evaluator.evaluate(cond, now=_NOW) is True
        # 把 mtime 拨回 2 小时前 → 超出 5 分钟窗口
        old_ts = _NOW.timestamp() - 7200
        os.utime(target, (old_ts, old_ts))
        assert evaluator.evaluate(cond, now=_NOW) is False

    def test_file_tilde_expansion(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        (tmp_path / "tilde.txt").write_text("x", encoding="utf-8")
        assert _evaluator().evaluate(file_condition("~/tilde.txt")) is True

    def test_file_blank_path_unmet(self) -> None:
        assert _evaluator().evaluate(file_condition("   ")) is False

    def test_task_recent_success(self) -> None:
        now_ms = _NOW.timestamp() * 1000.0
        repo = _TaskRepoStub(
            {"last_status": "succeeded", "last_run": now_ms - 60_000}
        )
        evaluator = _evaluator(task_repository=repo)
        assert (
            evaluator.evaluate(
                task_condition("t-1", within_minutes=60), now=_NOW
            )
            is True
        )

    def test_task_not_succeeded_unmet(self) -> None:
        now_ms = _NOW.timestamp() * 1000.0
        repo = _TaskRepoStub(
            {"last_status": "failed", "last_run": now_ms - 60_000}
        )
        evaluator = _evaluator(task_repository=repo)
        assert evaluator.evaluate(task_condition("t-1"), now=_NOW) is False

    def test_task_stale_or_future_unmet(self) -> None:
        now_ms = _NOW.timestamp() * 1000.0
        stale = _TaskRepoStub(
            {"last_status": "succeeded", "last_run": now_ms - 10 * 3600_000}
        )
        assert (
            _evaluator(task_repository=stale).evaluate(
                task_condition("t-1", within_minutes=120), now=_NOW
            )
            is False
        )
        future = _TaskRepoStub(
            {"last_status": "succeeded", "last_run": now_ms + 60_000}
        )
        assert (
            _evaluator(task_repository=future).evaluate(
                task_condition("t-1"), now=_NOW
            )
            is False
        )

    def test_task_missing_or_error_unmet(self) -> None:
        assert (
            _evaluator(task_repository=_TaskRepoStub(None)).evaluate(
                task_condition("t-1"), now=_NOW
            )
            is False
        )
        broken = _TaskRepoStub(exc=RuntimeError("db gone"))
        assert (
            _evaluator(task_repository=broken).evaluate(
                task_condition("t-1"), now=_NOW
            )
            is False
        )

    def test_condition_detail_texts(self) -> None:
        evaluator = _evaluator()
        assert evaluator._get_condition_detail(
            file_condition("/tmp/x.log")
        ) == "文件 /tmp/x.log（模式 exists）"
        assert (
            evaluator._get_condition_detail(task_condition("t-1"))
            == "定时任务 t-1 最近 120 分钟内成功执行"
        )


# ── G21：结果收件箱 ───────────────────────────────────────────────


class TestG21GoalInbox:
    def test_buckets_and_counts(self, setup_test_db: Any) -> None:
        repo = GoalRepository()
        now = _NOW

        repo.create(
            _mk_goal(
                "g-await",
                status=GoalStatus.AWAITING_ACCEPTANCE,
                delivery_summary="已完成交付",
                progress_updated_at=now - timedelta(minutes=5),
                require_acceptance=True,
            )
        )
        repo.create(
            _mk_goal(
                "g-blocked",
                status=GoalStatus.BLOCKED,
                status_reason={"code": "gate_failed", "detail": "pytest 失败"},
                progress_updated_at=now - timedelta(minutes=10),
            )
        )
        repo.create(
            _mk_goal(
                "g-failed",
                status=GoalStatus.FAILED,
                last_error="执行崩溃",
                progress_updated_at=now - timedelta(minutes=20),
            )
        )
        repo.create(
            _mk_goal(
                "g-usage",
                status=GoalStatus.USAGE_LIMITED,
                progress_updated_at=now - timedelta(minutes=30),
            )
        )
        repo.create(
            _mk_goal(
                "g-recovered",
                status=GoalStatus.PAUSED,
                status_reason={"code": "restart", "detail": "进程重启恢复"},
                progress_updated_at=now - timedelta(hours=1),
            )
        )
        repo.create(
            _mk_goal(
                "g-paused-plain",
                status=GoalStatus.PAUSED,
                status_reason={"code": "user", "detail": "用户暂停"},
            )
        )
        repo.create(
            _mk_goal(
                "g-done-recent",
                status=GoalStatus.COMPLETED,
                completed_at=now - timedelta(hours=2),
                delivery_summary="报告已生成",
                progress_updated_at=now - timedelta(hours=2),
            )
        )
        repo.create(
            _mk_goal(
                "g-done-old",
                status=GoalStatus.COMPLETED,
                completed_at=now - timedelta(days=30),
            )
        )

        inbox = build_goal_inbox(repo=repo, now=now)

        assert inbox["counts"] == {
            "awaiting_acceptance": 1,
            "needs_attention": 3,
            "recovered": 1,
            "recent_completed": 1,
            "total": 6,
        }
        assert [i["goal_id"] for i in inbox["awaiting_acceptance"]] == [
            "g-await"
        ]
        assert [i["goal_id"] for i in inbox["needs_attention"]] == [
            "g-blocked",
            "g-failed",
            "g-usage",
        ]
        assert [i["goal_id"] for i in inbox["recovered"]] == ["g-recovered"]
        assert [i["goal_id"] for i in inbox["recent_completed"]] == [
            "g-done-recent"
        ]

        awaiting = inbox["awaiting_acceptance"][0]
        assert awaiting["needs_action"] is True
        assert awaiting["summary"] == "已完成交付"
        assert awaiting["status"] == "awaiting_acceptance"

        blocked = inbox["needs_attention"][0]
        assert blocked["reason_code"] == "gate_failed"
        assert blocked["reason_detail"] == "pytest 失败"

        failed = next(
            i for i in inbox["needs_attention"] if i["goal_id"] == "g-failed"
        )
        assert failed["reason_detail"] == "执行崩溃"  # last_error 兜底

        done = inbox["recent_completed"][0]
        assert done["needs_action"] is False
        assert done["completed_at"] is not None

    def test_limit_truncates_buckets_but_not_counts(
        self, setup_test_db: Any
    ) -> None:
        repo = GoalRepository()
        now = _NOW
        for idx in range(3):
            repo.create(
                _mk_goal(
                    f"g-await-{idx}",
                    status=GoalStatus.AWAITING_ACCEPTANCE,
                    progress_updated_at=now - timedelta(minutes=idx + 1),
                )
            )

        inbox = build_goal_inbox(repo=repo, now=now, limit=1)

        assert inbox["counts"]["awaiting_acceptance"] == 3
        assert len(inbox["awaiting_acceptance"]) == 1
        # 按 updated_at 倒序：最近更新的在最前
        assert inbox["awaiting_acceptance"][0]["goal_id"] == "g-await-0"


# ── G21：恢复报告与崩溃对账 ─────────────────────────────────────────


class TestG21RecoveryReport:
    def test_report_records_recovered_goal(
        self, setup_test_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.services import task_recovery

        monkeypatch.setattr(task_recovery, "_last_recovery_report", None)
        repo = GoalRepository()
        repo.create(_mk_goal("g-run", status=GoalStatus.PENDING))
        repo.claim_and_start("g-run")

        recovered = task_recovery.recover_interrupted_goals(repo)
        assert recovered == 1
        report = task_recovery.get_last_recovery_report()
        assert report is not None
        assert report["goals"] == [
            {"goal_id": "g-run", "reason": "orphan", "settled_rounds": 0}
        ]
        assert report["orphaned_rounds"] == []
        # 深拷贝：改返回值不影响内部状态
        report["goals"].append({"goal_id": "junk"})
        assert task_recovery.get_last_recovery_report()["goals"] == [
            {"goal_id": "g-run", "reason": "orphan", "settled_rounds": 0}
        ]


class TestG21OrphanedRounds:
    def test_settles_open_rounds_for_non_running_goal(
        self, setup_test_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.services import task_recovery

        monkeypatch.setattr(task_recovery, "_last_recovery_report", None)
        repo = GoalRepository()
        repo.create(_mk_goal("g-paused", status=GoalStatus.PAUSED))
        repo.create(_mk_goal("g-running", status=GoalStatus.RUNNING))
        started = utc_now() - timedelta(minutes=10)
        repo.begin_execution_round("g-paused", 1, started)
        repo.begin_execution_round("g-running", 1, started)

        assert repo.find_goals_with_orphaned_open_rounds() == ["g-paused"]

        settled = task_recovery.recover_orphaned_goal_rounds(repo)
        assert settled == 1
        assert repo.list_open_rounds("g-paused") == []
        assert len(repo.list_open_rounds("g-running")) == 1
        # 目标状态不变，JSON 轮次补上结算轮
        paused = repo.get("g-paused")
        assert paused.status == GoalStatus.PAUSED
        assert len(paused.rounds) == 1
        report = task_recovery.get_last_recovery_report()
        assert report["orphaned_rounds"] == [
            {"goal_id": "g-paused", "settled_rounds": 1}
        ]
        # 幂等：再扫一遍不再结算
        assert task_recovery.recover_orphaned_goal_rounds(repo) == 0


# ── G22：fresh-context handoff 强化 ────────────────────────────────


class TestG22FreshContextEnhancements:
    def test_budget_line(self) -> None:
        goal = _mk_goal(
            budget=ExecutionBudget(max_rounds=5, max_tokens=2000, max_hours=2.0)
        )
        goal.current_round = 2
        goal.total_tokens_used = 350
        text = GoalService._fresh_context_text(goal)
        assert "预算：轮次 2/5，tokens 350/2000，时限 2.0h" in text

    def test_checkpoint_verification_hint(self) -> None:
        goal = _mk_goal(
            checkpoints=[
                Checkpoint(
                    id="cp-1",
                    type=CheckpointType.COMMAND,
                    description="单测全绿",
                    verification_command="pytest -q backend/tests/unit/test_x.py",
                ),
                Checkpoint(
                    id="cp-2",
                    type=CheckpointType.FILE,
                    description="报告已生成",
                    file_path="reports/final.pdf",
                ),
                Checkpoint(
                    id="cp-3",
                    type=CheckpointType.CUSTOM,
                    description="无 hint 检查点",
                ),
            ]
        )
        text = GoalService._fresh_context_text(goal)
        assert (
            "- 单测全绿（验证：pytest -q backend/tests/unit/test_x.py）"
            in text
        )
        assert "- 报告已生成（验证：reports/final.pdf）" in text
        assert "- 无 hint 检查点" in text

    def test_budget_cut_review_and_recent_trace(self) -> None:
        goal = _mk_goal()
        goal.rounds = [
            ExecutionRound(
                round_number=1,
                started_at=_NOW - timedelta(hours=2),
                tasks_executed=2,
                tasks_succeeded=1,
                verifier_verdict="incomplete",
            ),
            ExecutionRound(
                round_number=2,
                started_at=_NOW - timedelta(hours=1),
                tasks_executed=3,
                tasks_succeeded=3,
                error_message="部分失败",
                llm_review="[verifier/llm] 缺少最终报告",
                budget_cut="token-budget",
            ),
        ]
        text = GoalService._fresh_context_text(goal)
        assert (
            "截断：上一轮因 token-budget 预算触顶提前终止（部分进展已保留）。"
            in text
        )
        assert "复核意见：[verifier/llm] 缺少最终报告" in text
        assert (
            "最近轮次：第 1 轮 成功 1/2｜verdict incomplete；"
            "第 2 轮 成功 3/3｜截断 token-budget" in text
        )

    def test_review_not_duplicated_when_summary_uses_llm_review(self) -> None:
        goal = _mk_goal()
        goal.rounds = [
            ExecutionRound(
                round_number=1,
                started_at=_NOW,
                tasks_succeeded=1,
                llm_review="[verifier/llm] 一切顺利",
            )
        ]
        text = GoalService._fresh_context_text(goal)
        assert "摘要：[verifier/llm] 一切顺利" in text
        assert "复核意见：" not in text

    def test_evidence_gap_line(self) -> None:
        goal = _mk_goal()
        goal.rounds = [
            ExecutionRound(
                round_number=1,
                started_at=_NOW,
                tasks_succeeded=1,
                evidence_results=[
                    {
                        "requirement": "file reports/final.pdf",
                        "kind": "file",
                        "passed": False,
                        "detail": "文件尚未生成",
                        "advisory": False,
                    },
                    {
                        "requirement": "cmd pytest -q",
                        "kind": "cmd",
                        "passed": True,
                        "detail": "退出码 0（1.2s）",
                        "advisory": False,
                    },
                ],
            )
        ]
        text = GoalService._fresh_context_text(goal)
        assert "证据缺口：file reports/final.pdf" in text
        # 通过的要求不应被报为缺口
        assert "证据缺口：cmd" not in text
        assert "cmd pytest -q" not in text
