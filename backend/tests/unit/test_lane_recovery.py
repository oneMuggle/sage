"""lane_recovery 单元测试（M7 崩溃恢复 + P2-T 有界自动续跑）。

覆盖：
1. 无孤儿 lane → 返回空结果
2. 孤儿 lane + run running + 未超尝试上限 → 有界自动续跑（pending + attempts+1）
3. 续跑次数耗尽 → failed attempts_exhausted，记入 exhausted_task_ids
4. env/参数关闭自动续跑（limit=0）→ 保持旧 failed 行为
5. run 已非 running → 不自动续跑，任务 failed orphaned_after_restart
6. 多孤儿 lane 同 run → 各自续跑，run 只置 interrupted 一次
7. 二次重启消耗第二次尝试，第三次耗尽
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

import pytest

from backend.data.orch_run_repo import OrchRun, OrchRunRepository
from backend.data.orch_task_repo import OrchTaskRepository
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
        self.failed_lanes: List[Tuple[str, Optional[str]]] = []

    def get_stalled_lanes(self, stalled_after_ms: int = 300_000) -> List[Lane]:
        return self._stalled  # type: ignore[return-value]

    def mark_failed(self, lane_id: str, error: Optional[str] = None) -> bool:
        self.failed_lanes.append((lane_id, error))
        return True


def _seed_run(run_id: str, status: str = "running") -> None:
    OrchRunRepository().upsert(
        OrchRun(
            run_id=run_id,
            session_id="sess-recovery",
            status=status,
            created_at=int(time.time() * 1000),
            plan_json='{"tasks": []}',
        )
    )


def _seed_task(
    run_id: str,
    task_id: str = "t1",
    status: str = "running",
    resume_attempts: int = 0,
) -> None:
    repo = OrchTaskRepository()
    repo.upsert_state(
        task_id=task_id,
        run_id=run_id,
        agent_id="researcher",
        goal="goal",
        status=status,
    )
    if resume_attempts:
        conn = repo.db.get_connection()
        conn.execute(
            "UPDATE orch_tasks SET resume_attempts = ? WHERE run_id = ? AND task_id = ?",
            (resume_attempts, run_id, task_id),
        )
        conn.commit()


def test_no_stalled_lanes_returns_empty():
    """无孤儿 lane → 返回空结果，无任何写操作。"""
    registry = _FakeRegistry(stalled=[])
    result = reconcile_orphaned_lanes(registry=registry)
    assert result.orphaned_lane_ids == []
    assert result.interrupted_run_ids == []
    assert result.resumed_task_ids == []
    assert result.exhausted_task_ids == []
    assert "未知" in result.resume_prompt
    assert registry.failed_lanes == []


def test_orphaned_lane_auto_resumes_task_within_bound():
    """孤儿 lane + run running → write-ahead 续跑：pending + attempts+1 + 释放 claim。"""
    _seed_run("run-a", "running")
    _seed_task("run-a", "t1", "running")
    registry = _FakeRegistry(
        stalled=[_FakeLane(lane_id="lane-a-t1", task_id="t1", run_id="run-a")]
    )

    result = reconcile_orphaned_lanes(registry=registry, max_resume_attempts=2)

    assert result.orphaned_lane_ids == ["lane-a-t1"]
    assert result.resumed_task_ids == ["t1"]
    assert result.exhausted_task_ids == []
    assert result.interrupted_run_ids == ["run-a"]
    task = OrchTaskRepository().get("run-a", "t1")
    assert task.status == "pending"
    assert task.resume_attempts == 1
    assert task.claim_owner is None
    assert task.error is None
    assert OrchRunRepository().get("run-a").status == "interrupted"
    assert registry.failed_lanes == [("lane-a-t1", "orphaned_after_restart")]


def test_bounded_resume_exhausts_after_max_attempts():
    """attempts 已达上限 → failed resume_attempts_exhausted，等人工处理。"""
    _seed_run("run-b", "running")
    _seed_task("run-b", "t1", "failed", resume_attempts=2)
    registry = _FakeRegistry(
        stalled=[_FakeLane(lane_id="lane-b-t1", task_id="t1", run_id="run-b")]
    )

    result = reconcile_orphaned_lanes(registry=registry, max_resume_attempts=2)

    assert result.resumed_task_ids == []
    assert result.exhausted_task_ids == ["t1"]
    assert result.interrupted_run_ids == ["run-b"]
    task = OrchTaskRepository().get("run-b", "t1")
    assert task.status == "failed"
    assert "resume_attempts_exhausted" in (task.error or "")
    assert task.resume_attempts == 2


def test_resume_disabled_when_limit_zero():
    """max_resume_attempts=0 → 关闭自动续跑，保持旧 failed 行为。"""
    _seed_run("run-c", "running")
    _seed_task("run-c", "t1", "running")
    registry = _FakeRegistry(
        stalled=[_FakeLane(lane_id="lane-c-t1", task_id="t1", run_id="run-c")]
    )

    result = reconcile_orphaned_lanes(registry=registry, max_resume_attempts=0)

    assert result.resumed_task_ids == []
    assert result.exhausted_task_ids == []
    task = OrchTaskRepository().get("run-c", "t1")
    assert task.status == "failed"
    assert task.error == "orphaned_after_restart"
    assert task.resume_attempts == 0


def test_run_not_running_marks_task_failed_without_resume():
    """run 已非 running → 不自动续跑，任务 failed orphaned_after_restart。"""
    _seed_run("run-d", "completed")
    _seed_task("run-d", "t1", "running")
    registry = _FakeRegistry(
        stalled=[_FakeLane(lane_id="lane-d-t1", task_id="t1", run_id="run-d")]
    )

    result = reconcile_orphaned_lanes(registry=registry, max_resume_attempts=2)

    assert result.resumed_task_ids == []
    assert result.exhausted_task_ids == []
    assert result.interrupted_run_ids == []
    task = OrchTaskRepository().get("run-d", "t1")
    assert task.status == "failed"
    assert task.error == "orphaned_after_restart"
    assert OrchRunRepository().get("run-d").status == "completed"


def test_multiple_orphaned_lanes_same_run():
    """多个孤儿 lane 同属一个 run → 各自续跑，run 只置 interrupted 一次。"""
    _seed_run("run-x", "running")
    _seed_task("run-x", "task-a", "running")
    _seed_task("run-x", "task-b", "running")
    registry = _FakeRegistry(
        stalled=[
            _FakeLane(lane_id="lane-1", task_id="task-a", run_id="run-x"),
            _FakeLane(lane_id="lane-2", task_id="task-b", run_id="run-x"),
        ]
    )

    result = reconcile_orphaned_lanes(registry=registry, max_resume_attempts=2)

    assert set(result.orphaned_lane_ids) == {"lane-1", "lane-2"}
    assert set(result.resumed_task_ids) == {"task-a", "task-b"}
    assert result.interrupted_run_ids == ["run-x"]
    assert len(registry.failed_lanes) == 2
    assert OrchRunRepository().get("run-x").status == "interrupted"
    assert OrchTaskRepository().get("run-x", "task-a").resume_attempts == 1
    assert OrchTaskRepository().get("run-x", "task-b").resume_attempts == 1


def test_second_restart_consumes_second_attempt_then_exhausts():
    """二次重启消耗第二次尝试；第三次（attempts 满）耗尽为 failed。"""
    _seed_run("run-e", "running")
    _seed_task("run-e", "t1", "pending", resume_attempts=1)
    lane = _FakeLane(lane_id="lane-e-t1", task_id="t1", run_id="run-e")
    registry = _FakeRegistry(stalled=[lane])

    result2 = reconcile_orphaned_lanes(registry=registry, max_resume_attempts=2)

    assert result2.resumed_task_ids == ["t1"]
    assert OrchTaskRepository().get("run-e", "t1").resume_attempts == 2

    # 让 run 再次进入 running（模拟续跑后再次崩溃）
    OrchRunRepository().update_status("run-e", "running")
    result3 = reconcile_orphaned_lanes(registry=registry, max_resume_attempts=2)
    assert result3.resumed_task_ids == []
    assert result3.exhausted_task_ids == ["t1"]
    task = OrchTaskRepository().get("run-e", "t1")
    assert task.status == "failed"
    assert "resume_attempts_exhausted" in (task.error or "")


def test_lane_without_persisted_task_does_not_crash():
    """孤儿 lane 找不到任务行（未落库/旧数据）→ 不抛错，仍对账 lane。"""
    _seed_run("run-f", "running")
    registry = _FakeRegistry(
        stalled=[_FakeLane(lane_id="lane-f", task_id="ghost", run_id="run-f")]
    )

    result = reconcile_orphaned_lanes(registry=registry, max_resume_attempts=2)

    assert result.orphaned_lane_ids == ["lane-f"]
    assert result.resumed_task_ids == []
    assert result.exhausted_task_ids == []
    assert result.interrupted_run_ids == ["run-f"]
