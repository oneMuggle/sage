# ruff: noqa: UP006, UP007, UP035, UP017, DTZ001, DTZ003 — release/win7 Python 3.8 兼容 + 测试合成时间
"""Goal 生命周期 P4 单测：G23 收件箱动作矩阵 / G24 恢复历史持久化 / G25 事件条件 watcher。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from backend.data.goal_repository import GoalRepository
from backend.domain.autonomous_goals import Goal, GoalStatus
from backend.domain.execution_conditions import (
    TriggerMode,
    file_condition,
    task_condition,
)
from backend.services.goal_condition_watcher import (
    CONDITION_WATCHER_ENV,
    GoalConditionWatcher,
    notify_task_succeeded,
    start_condition_watcher,
    stop_condition_watcher,
)
from backend.services.goal_inbox import _actions_for, build_goal_inbox

pytestmark = pytest.mark.unit

#: 测试用固定"当前时间"（UTC）。
_NOW = datetime(2026, 12, 31, 8, 0, tzinfo=timezone.utc)


def _mk_goal(goal_id: str = "goal-p4", **kwargs: Any) -> Goal:
    defaults: Dict[str, Any] = {
        "id": goal_id,
        "name": f"目标-{goal_id}",
        "description": "P4 测试目标",
    }
    defaults.update(kwargs)
    return Goal(**defaults)


def _conditional_goal(
    goal_id: str = "g-cond",
    conditions: Optional[List[Any]] = None,
    **kwargs: Any,
) -> Goal:
    kwargs.setdefault("trigger_mode", TriggerMode.CONDITIONAL)
    kwargs.setdefault("execution_conditions", list(conditions or []))
    return _mk_goal(goal_id, **kwargs)


class _FakeScheduler:
    """假调度器：run_scheduler_tick 只计数。"""

    def __init__(self) -> None:
        self.ticks = 0

    async def run_scheduler_tick(self) -> None:
        self.ticks += 1


# ── G23：收件箱动作矩阵 ────────────────────────────────────────────


class TestG23ActionsMatrix:
    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            (GoalStatus.AWAITING_ACCEPTANCE, ["accept", "reject"]),
            (GoalStatus.BLOCKED, ["resume", "cancel"]),
            (GoalStatus.USAGE_LIMITED, ["resume", "cancel"]),
            (GoalStatus.PAUSED, ["resume", "cancel"]),
            (GoalStatus.FAILED, []),
            (GoalStatus.COMPLETED, []),
            (GoalStatus.CANCELLED, []),
            (GoalStatus.PENDING, []),
            (GoalStatus.RUNNING, []),
            (GoalStatus.WAITING, []),
            (GoalStatus.DISARMED, []),
        ],
    )
    def test_actions_for_status(
        self, status: GoalStatus, expected: List[str]
    ) -> None:
        assert _actions_for(_mk_goal("g-act", status=status)) == expected

    def test_inbox_items_carry_actions(self, setup_test_db: Any) -> None:
        repo = GoalRepository()
        repo.create(
            _mk_goal(
                "g-await",
                status=GoalStatus.AWAITING_ACCEPTANCE,
                require_acceptance=True,
                progress_updated_at=_NOW - timedelta(minutes=5),
            )
        )
        repo.create(
            _mk_goal(
                "g-blocked",
                status=GoalStatus.BLOCKED,
                status_reason={"code": "gate_failed", "detail": "pytest 失败"},
                progress_updated_at=_NOW - timedelta(minutes=10),
            )
        )
        repo.create(
            _mk_goal(
                "g-recovered",
                status=GoalStatus.PAUSED,
                status_reason={"code": "restart", "detail": "进程重启恢复"},
                progress_updated_at=_NOW - timedelta(minutes=15),
            )
        )
        repo.create(
            _mk_goal(
                "g-done",
                status=GoalStatus.COMPLETED,
                completed_at=_NOW - timedelta(hours=1),
                progress_updated_at=_NOW - timedelta(hours=1),
            )
        )

        inbox = build_goal_inbox(repo=repo, now=_NOW)

        assert inbox["awaiting_acceptance"][0]["actions"] == [
            "accept",
            "reject",
        ]
        assert inbox["needs_attention"][0]["actions"] == ["resume", "cancel"]
        assert inbox["recovered"][0]["actions"] == ["resume", "cancel"]
        assert inbox["recent_completed"][0]["actions"] == []


# ── G24：恢复报告持久化历史 ─────────────────────────────────────────


class TestG24RecoveryHistory:
    @staticmethod
    def _report(
        recovered_at: str, goals: Optional[List[Dict[str, Any]]] = None
    ) -> Dict[str, Any]:
        return {
            "recovered_at": recovered_at,
            "goals": goals if goals is not None else [],
            "orphaned_rounds": [],
        }

    def test_persist_upserts_by_recovered_at(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.services import task_recovery

        history_path = tmp_path / "goal_recovery_reports.json"
        monkeypatch.setattr(
            task_recovery,
            "_last_recovery_report",
            self._report(
                "2026-12-31T08:00:00+00:00",
                [{"goal_id": "g-1", "reason": "orphan", "settled_rounds": 0}],
            ),
        )
        task_recovery.persist_last_recovery_report(path=history_path)
        # 同一 recovered_at 再持久化（如 orphaned_rounds 阶段补写）→ 替换不追加
        monkeypatch.setattr(
            task_recovery,
            "_last_recovery_report",
            self._report(
                "2026-12-31T08:00:00+00:00",
                [{"goal_id": "g-1", "reason": "orphan", "settled_rounds": 2}],
            ),
        )
        task_recovery.persist_last_recovery_report(path=history_path)

        data = json.loads(history_path.read_text(encoding="utf-8"))
        assert len(data) == 1
        assert data[0]["goals"][0]["settled_rounds"] == 2

    def test_persist_truncates_to_max(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.services import task_recovery

        history_path = tmp_path / "history.json"
        total = task_recovery.RECOVERY_HISTORY_MAX + 3
        for idx in range(total):
            stamp = f"2026-12-31T08:{idx:02d}:00+00:00"
            monkeypatch.setattr(
                task_recovery,
                "_last_recovery_report",
                self._report(stamp),
            )
            task_recovery.persist_last_recovery_report(path=history_path)

        data = json.loads(history_path.read_text(encoding="utf-8"))
        assert len(data) == task_recovery.RECOVERY_HISTORY_MAX
        # 保留最近 10 条：最早的 3 条被裁掉
        assert data[0]["recovered_at"] == "2026-12-31T08:03:00+00:00"
        assert data[-1]["recovered_at"] == f"2026-12-31T08:{total - 1:02d}:00+00:00"

    def test_persist_silent_when_no_report(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.services import task_recovery

        path = tmp_path / "h.json"
        monkeypatch.setattr(task_recovery, "_last_recovery_report", None)
        task_recovery.persist_last_recovery_report(path=path)
        assert not path.exists()

    def test_get_recovery_history_sorted_desc_and_limited(
        self, tmp_path: Path
    ) -> None:
        from backend.services import task_recovery

        path = tmp_path / "history.json"
        path.write_text(
            json.dumps(
                [
                    self._report("2026-12-31T06:00:00+00:00"),
                    self._report("2026-12-31T08:00:00+00:00"),
                    self._report("2026-12-31T07:00:00+00:00"),
                ]
            ),
            encoding="utf-8",
        )
        items = task_recovery.get_recovery_history(path=path, limit=2)
        assert [it["recovered_at"] for it in items] == [
            "2026-12-31T08:00:00+00:00",
            "2026-12-31T07:00:00+00:00",
        ]
        # 深拷贝：改返回值不影响后续读取
        items[0]["goals"].append({"goal_id": "junk"})
        assert (
            task_recovery.get_recovery_history(path=path, limit=2)[0]["goals"]
            == []
        )

    def test_get_recovery_history_missing_or_corrupt(
        self, tmp_path: Path
    ) -> None:
        from backend.services import task_recovery

        assert task_recovery.get_recovery_history(path=tmp_path / "no.json") == []
        corrupt = tmp_path / "bad.json"
        corrupt.write_text("{not json", encoding="utf-8")
        assert task_recovery.get_recovery_history(path=corrupt) == []
        not_list = tmp_path / "obj.json"
        not_list.write_text(json.dumps({"x": 1}), encoding="utf-8")
        assert task_recovery.get_recovery_history(path=not_list) == []


# ── G25：事件条件即时触发 watcher ────────────────────────────────────


class TestG25ConditionWatcherFile:
    @pytest.mark.asyncio()
    async def test_first_watch_builds_baseline_only(self) -> None:
        scheduler = _FakeScheduler()
        state = {"value": (False, None)}

        def probe(path: str) -> Any:
            return state["value"]

        goals = [
            _conditional_goal(
                "g-file", conditions=[file_condition("/tmp/p4-watch.log")]
            )
        ]
        watcher = GoalConditionWatcher(
            scheduler,
            list_pending=lambda: goals,
            stat_probe=probe,
        )
        # 首轮只建基线，不触发（旧状态不是事件）
        assert await watcher.watch_once() == 0
        assert scheduler.ticks == 0
        # 状态不变 → 不触发
        assert await watcher.watch_once() == 0
        assert scheduler.ticks == 0
        # 文件出现 → 触发一次 tick
        state["value"] = (True, 1.0)
        assert await watcher.watch_once() == 1
        await asyncio.sleep(0)
        assert scheduler.ticks == 1

    @pytest.mark.asyncio()
    async def test_new_path_added_does_not_trigger(self) -> None:
        scheduler = _FakeScheduler()
        conds = [
            _conditional_goal(
                "g-file", conditions=[file_condition("/tmp/p4-a.log")]
            )
        ]
        probes = {"/tmp/p4-a.log": (False, None), "/tmp/p4-b.log": (False, None)}
        watcher = GoalConditionWatcher(
            scheduler,
            list_pending=lambda: conds,
            stat_probe=lambda path: probes[path],
        )
        assert await watcher.watch_once() == 0  # 基线：仅 a
        conds[0] = _conditional_goal(
            "g-file",
            conditions=[
                file_condition("/tmp/p4-a.log"),
                file_condition("/tmp/p4-b.log"),
            ],
        )
        # b 是新加入观察的 path（上轮快照中没有）→ 不算事件
        assert await watcher.watch_once() == 0
        assert scheduler.ticks == 0

    @pytest.mark.asyncio()
    async def test_no_paths_clears_baseline(self) -> None:
        scheduler = _FakeScheduler()
        goals: List[Any] = [
            _conditional_goal(
                "g-file", conditions=[file_condition("/tmp/p4-c.log")]
            )
        ]
        watcher = GoalConditionWatcher(
            scheduler,
            list_pending=lambda: goals,
            stat_probe=lambda path: (True, 5.0),
        )
        assert await watcher.watch_once() == 0  # 建立基线
        goals.clear()
        # 没有待观察 path → 清空基线
        assert await watcher.watch_once() == 0
        goals.append(
            _conditional_goal(
                "g-file", conditions=[file_condition("/tmp/p4-c.log")]
            )
        )
        # 基线已清 → 重新建立，即便状态与旧基线不同也不触发
        assert await watcher.watch_once() == 0
        assert scheduler.ticks == 0

    @pytest.mark.asyncio()
    async def test_multiple_changed_paths_trigger_capped(self) -> None:
        scheduler = _FakeScheduler()
        state = {"value": (False, None)}
        goals = [
            _conditional_goal(
                "g-file",
                conditions=[
                    file_condition("/tmp/p4-x.log"),
                    file_condition("/tmp/p4-y.log"),
                ],
            )
        ]
        watcher = GoalConditionWatcher(
            scheduler,
            list_pending=lambda: goals,
            stat_probe=lambda path: state["value"],
        )
        assert await watcher.watch_once() == 0  # 基线
        state["value"] = (True, 2.0)
        assert await watcher.watch_once() == 1  # 返回值封顶 1
        await asyncio.sleep(0)
        assert scheduler.ticks >= 1

    @pytest.mark.asyncio()
    async def test_filters_non_pending_and_non_conditional(self) -> None:
        scheduler = _FakeScheduler()
        probed: List[str] = []

        def probe(path: str) -> Any:
            probed.append(path)
            return (False, None)

        goals = [
            # PAUSED 目标不参与
            _conditional_goal(
                "g-paused",
                conditions=[file_condition("/tmp/p4-paused.log")],
                status=GoalStatus.PAUSED,
            ),
            # 非条件触发模式不参与
            _mk_goal(
                "g-immediate",
                trigger_mode=TriggerMode.IMMEDIATE,
                execution_conditions=[file_condition("/tmp/p4-imm.log")],
            ),
        ]
        watcher = GoalConditionWatcher(
            scheduler,
            list_pending=lambda: goals,
            stat_probe=probe,
        )
        assert await watcher.watch_once() == 0
        assert probed == []

    @pytest.mark.asyncio()
    async def test_list_pending_error_fail_open(self) -> None:
        scheduler = _FakeScheduler()

        def broken() -> List[Any]:
            raise RuntimeError("db gone")

        watcher = GoalConditionWatcher(scheduler, list_pending=broken)
        assert await watcher.watch_once() == 0
        assert watcher.notify_task_succeeded("t-1") == 0
        assert scheduler.ticks == 0


class TestG25ConditionWatcherTask:
    @pytest.mark.asyncio()
    async def test_notify_task_succeeded_matches(self) -> None:
        scheduler = _FakeScheduler()
        goals = [
            _conditional_goal(
                "g-task", conditions=[task_condition("t-1", within_minutes=60)]
            )
        ]
        watcher = GoalConditionWatcher(scheduler, list_pending=lambda: goals)
        assert watcher.notify_task_succeeded("t-1") == 1
        await asyncio.sleep(0)
        assert scheduler.ticks == 1
        # 未匹配的 task_id / 空值 → 不触发
        assert watcher.notify_task_succeeded("t-other") == 0
        assert watcher.notify_task_succeeded("  ") == 0
        await asyncio.sleep(0)
        assert scheduler.ticks == 1

    def test_trigger_without_running_loop_returns_zero(self) -> None:
        scheduler = _FakeScheduler()
        goals = [
            _conditional_goal("g-task", conditions=[task_condition("t-1")])
        ]
        watcher = GoalConditionWatcher(scheduler, list_pending=lambda: goals)
        assert watcher.notify_task_succeeded("t-1") == 0


class TestG25ModuleWiring:
    @pytest.mark.asyncio()
    async def test_start_disabled_by_env(self) -> None:
        stop_condition_watcher()
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv(CONDITION_WATCHER_ENV, "0")
            assert start_condition_watcher(_FakeScheduler()) is None

    @pytest.mark.asyncio()
    async def test_start_idempotent_and_stop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.services import goal_condition_watcher as mod

        monkeypatch.setenv(CONDITION_WATCHER_ENV, "1")
        monkeypatch.setattr(mod, "_default_list_pending", lambda: [])
        stop_condition_watcher()
        try:
            watcher = start_condition_watcher(
                _FakeScheduler(), poll_interval=0.05
            )
            assert watcher is not None
            # 幂等：重复启动返回同一实例
            assert start_condition_watcher(_FakeScheduler()) is watcher
        finally:
            stop_condition_watcher()
        assert mod._watcher is None
        # 停止后全局通知入口静默返回 0
        assert notify_task_succeeded("t-1") == 0
