"""lane_recovery 单元测试（M7 崩溃恢复）。

覆盖三条路径：
1. 无孤儿 lane → 返回空结果
2. 有孤儿 lane 但其 run 已非 running → lane 置 failed，run 不变
3. 有孤儿 lane 且其 run 仍 running → lane 置 failed + run 置 interrupted
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional
from unittest.mock import MagicMock, patch

import pytest

from backend.orchestration.lane_recovery import (
    reconcile_orphaned_lanes,
)
from backend.orchestration.models import Lane, LaneStatus

pytestmark = pytest.mark.unit


@dataclass
class _FakeLane:
    """最小化 Lane stub（只含 reconcile 用到的字段）。"""

    lane_id: str
    task_id: str
    status: LaneStatus = LaneStatus.RUNNING
    run_id: Optional[str] = None


class _FakeRegistry:
    """LaneRegistry 替身：get_stalled_lanes 返回预设列表，mark_failed 记日志。"""

    def __init__(self, stalled: List[_FakeLane]):
        self._stalled = stalled
        self.failed_lanes: List[tuple[str, Optional[str]]] = []

    def get_stalled_lanes(self, stalled_after_ms: int = 300_000) -> List[Lane]:
        return self._stalled  # type: ignore[return-value]

    def mark_failed(self, lane_id: str, error: Optional[str] = None) -> bool:
        self.failed_lanes.append((lane_id, error))
        return True


class _FakeRunRepo:
    """OrchRunRepository 替身：按 run_id 返回预设 run 状态。"""

    def __init__(self, runs_by_id: dict):
        self._runs_by_id = runs_by_id
        self.updated_statuses: List[tuple[str, str]] = []

    def get(self, run_id: str):
        return self._runs_by_id.get(run_id)

    def update_status(self, run_id: str, status: str) -> None:
        self.updated_statuses.append((run_id, status))


@dataclass
class _FakeRun:
    run_id: str
    status: str


def test_no_stalled_lanes_returns_empty():
    """无孤儿 lane → 返回空结果，无任何写操作。"""
    registry = _FakeRegistry(stalled=[])
    result = reconcile_orphaned_lanes(registry=registry)
    assert result.orphaned_lane_ids == []
    assert result.interrupted_run_ids == []
    assert registry.failed_lanes == []


@patch("backend.orchestration.lane_recovery.OrchRunRepository")
@patch("backend.orchestration.lane_recovery.OrchTaskRepository")
def test_orphaned_lane_marks_task_row_failed(mock_task_repo_cls, mock_run_repo_cls):
    """C3：孤儿 lane 对账同步任务行 failed（interrupted 续跑可见性）。"""
    lane = _FakeLane(
        lane_id="lane-run-9-t1", task_id="task-t1", run_id="run-9"
    )
    registry = _FakeRegistry(stalled=[lane])
    fake_run_repo = _FakeRunRepo({"run-9": _FakeRun("run-9", "running")})
    mock_run_repo_cls.return_value = fake_run_repo

    result = reconcile_orphaned_lanes(registry=registry)

    assert result.orphaned_lane_ids == ["lane-run-9-t1"]
    mock_task_repo_cls.return_value.mark_failed.assert_called_once_with(
        "run-9", "task-t1", "orphaned_after_restart"
    )


@patch("backend.orchestration.lane_recovery.OrchRunRepository")
@patch("backend.orchestration.lane_recovery._get_run_id_by_task_id")
def test_lane_run_id_preferred_over_task_lookup(mock_lookup, mock_run_repo_cls):
    """v30（2026-12-05）：lane 自带 run_id 时不再经 task_id 反查（并发 run 归属不定）。"""
    lane = _FakeLane(lane_id="lane-run-9-t1", task_id="task-1", run_id="run-9")
    registry = _FakeRegistry(stalled=[lane])
    fake_run_repo = _FakeRunRepo({"run-9": _FakeRun("run-9", "running")})
    mock_run_repo_cls.return_value = fake_run_repo

    result = reconcile_orphaned_lanes(registry=registry)

    mock_lookup.assert_not_called()
    assert result.orphaned_lane_ids == ["lane-run-9-t1"]
    assert result.interrupted_run_ids == ["run-9"]
    assert fake_run_repo.updated_statuses == [("run-9", "interrupted")]


@patch("backend.orchestration.lane_recovery.OrchRunRepository")
@patch("backend.orchestration.lane_recovery.get_database")
def test_orphaned_lane_but_run_not_running(mock_db, mock_run_repo_cls):
    """lane 孤儿但其 run 已非 running → lane 置 failed，run 不变。"""
    lane = _FakeLane(lane_id="lane-abc", task_id="task-1")
    registry = _FakeRegistry(stalled=[lane])
    # run 已是 completed 状态
    fake_run_repo = _FakeRunRepo({"run-1": _FakeRun("run-1", "completed")})
    mock_run_repo_cls.return_value = fake_run_repo
    # mock DB cursor: task-1 → run-1
    mock_cursor = MagicMock()
    mock_cursor.fetchone.return_value = {"run_id": "run-1"}
    mock_db.return_value.get_connection.return_value.cursor.return_value = mock_cursor

    result = reconcile_orphaned_lanes(registry=registry)

    assert result.orphaned_lane_ids == ["lane-abc"]
    assert result.interrupted_run_ids == []  # run 已非 running，不置 interrupted
    assert registry.failed_lanes == [("lane-abc", "orphaned_after_restart")]
    assert fake_run_repo.updated_statuses == []  # run 状态未变


@patch("backend.orchestration.lane_recovery.OrchRunRepository")
@patch("backend.orchestration.lane_recovery.get_database")
def test_orphaned_lane_and_run_still_running(mock_db, mock_run_repo_cls):
    """lane 孤儿且 run 仍 running → lane 置 failed + run 置 interrupted。"""
    lane = _FakeLane(lane_id="lane-xyz", task_id="task-2")
    registry = _FakeRegistry(stalled=[lane])
    # run 仍是 running 状态
    fake_run_repo = _FakeRunRepo({"run-2": _FakeRun("run-2", "running")})
    mock_run_repo_cls.return_value = fake_run_repo
    # mock DB cursor: task-2 → run-2
    mock_cursor = MagicMock()
    mock_cursor.fetchone.return_value = {"run_id": "run-2"}
    mock_db.return_value.get_connection.return_value.cursor.return_value = mock_cursor

    result = reconcile_orphaned_lanes(registry=registry)

    assert result.orphaned_lane_ids == ["lane-xyz"]
    assert result.interrupted_run_ids == ["run-2"]
    assert registry.failed_lanes == [("lane-xyz", "orphaned_after_restart")]
    assert fake_run_repo.updated_statuses == [("run-2", "interrupted")]


@patch("backend.orchestration.lane_recovery.OrchRunRepository")
@patch("backend.orchestration.lane_recovery.get_database")
def test_multiple_orphaned_lanes_same_run(mock_db, mock_run_repo_cls):
    """多个孤儿 lane 同属一个 run → run 只置 interrupted 一次。"""
    lane1 = _FakeLane(lane_id="lane-1", task_id="task-a")
    lane2 = _FakeLane(lane_id="lane-2", task_id="task-b")
    registry = _FakeRegistry(stalled=[lane1, lane2])
    fake_run_repo = _FakeRunRepo({"run-x": _FakeRun("run-x", "running")})
    mock_run_repo_cls.return_value = fake_run_repo
    # mock DB cursor: 两次调用分别返回 run-x
    mock_cursor = MagicMock()
    mock_cursor.fetchone.side_effect = [{"run_id": "run-x"}, {"run_id": "run-x"}]
    mock_db.return_value.get_connection.return_value.cursor.return_value = mock_cursor

    result = reconcile_orphaned_lanes(registry=registry)

    assert set(result.orphaned_lane_ids) == {"lane-1", "lane-2"}
    assert result.interrupted_run_ids == ["run-x"]  # 去重后只一次
    assert len(registry.failed_lanes) == 2
    assert fake_run_repo.updated_statuses == [("run-x", "interrupted")]
