"""Tests for SnapshotStore — Phase 1 backend observability."""

from __future__ import annotations

import pytest

from backend.domain.orch_events import make_event
from backend.orchestration.snapshot_store import SnapshotStore


@pytest.mark.asyncio()
async def test_apply_run_event_updates_status():
    store = SnapshotStore()
    event = make_event(run_id="run-1", seq=0, event_type="run.started", producer="test")
    await store.apply_event(event)
    snapshot = store.get_run_snapshot("run-1")
    assert snapshot is not None
    assert snapshot.status == "running"
    assert snapshot.run_id == "run-1"


@pytest.mark.asyncio()
async def test_apply_task_event_creates_task():
    store = SnapshotStore()
    event = make_event(
        run_id="run-1",
        seq=0,
        event_type="task.created",
        producer="test",
        entity={"task_id": "t1", "agent_id": "researcher"},
        payload={"agent_id": "researcher", "goal": "research topic"},
    )
    await store.apply_event(event)
    snapshot = store.get_run_snapshot("run-1")
    assert snapshot is not None
    assert len(snapshot.tasks) == 1
    assert snapshot.tasks[0].task_id == "t1"
    assert snapshot.tasks[0].status == "pending"


@pytest.mark.asyncio()
async def test_old_worker_cannot_overwrite_new_state():
    store = SnapshotStore()
    new = make_event(
        run_id="run-1", seq=0, event_type="run.completed",
        producer="test", producer_generation=2,
    )
    await store.apply_event(new)
    old = make_event(
        run_id="run-1", seq=1, event_type="run.started",
        producer="test", producer_generation=1,
    )
    await store.apply_event(old)
    snapshot = store.get_run_snapshot("run-1")
    assert snapshot.status == "completed"


@pytest.mark.asyncio()
async def test_summary_counts_tasks_by_status():
    store = SnapshotStore()
    await store.apply_event(make_event(
        run_id="run-1", seq=0, event_type="task.created", producer="test",
        entity={"task_id": "t1"}, payload={"agent_id": "a", "goal": "g"},
    ))
    await store.apply_event(make_event(
        run_id="run-1", seq=0, event_type="task.started", producer="test",
        entity={"task_id": "t1"},
    ))
    await store.apply_event(make_event(
        run_id="run-1", seq=0, event_type="task.created", producer="test",
        entity={"task_id": "t2"}, payload={"agent_id": "b", "goal": "g2"},
    ))
    snapshot = store.get_run_snapshot("run-1")
    assert snapshot.summary["total"] == 2
    assert snapshot.summary.get("running", 0) == 1
    assert snapshot.summary.get("pending", 0) == 1


@pytest.mark.asyncio()
async def test_unknown_run_returns_none():
    store = SnapshotStore()
    assert store.get_run_snapshot("nonexistent") is None


@pytest.mark.asyncio()
async def test_list_run_ids():
    store = SnapshotStore()
    await store.apply_event(make_event(run_id="run-1", seq=0, event_type="run.created", producer="test"))
    await store.apply_event(make_event(run_id="run-2", seq=0, event_type="run.created", producer="test"))
    assert set(store.list_run_ids()) == {"run-1", "run-2"}


@pytest.mark.asyncio()
async def test_task_skipped_marks_terminal_skipped():
    """2026-12-08：task.skipped 是规范终态（cascade=skip / 步骤确认 skip）。"""
    store = SnapshotStore()
    await store.apply_event(make_event(
        run_id="run-1", seq=0, event_type="task.created", producer="test",
        entity={"task_id": "t1"}, payload={"agent_id": "a", "goal": "g"},
    ))
    await store.apply_event(make_event(
        run_id="run-1", seq=0, event_type="task.skipped", producer="test",
        entity={"task_id": "t1"}, payload={"reason": "blocked_by_failed:t0"},
    ))
    snapshot = store.get_run_snapshot("run-1")
    assert snapshot is not None
    task = snapshot.tasks[0]
    assert task.status == "skipped"
    assert task.error == "blocked_by_failed:t0"
    assert snapshot.summary.get("skipped", 0) == 1


@pytest.mark.asyncio()
async def test_task_payload_carries_blocked_by_and_label():
    """2026-12-08：生命周期 payload 的依赖/标签进入快照（依赖图数据源）。"""
    store = SnapshotStore()
    await store.apply_event(make_event(
        run_id="run-1", seq=0, event_type="task.queued", producer="test",
        entity={"task_id": "t2"},
        payload={
            "agent_id": "coder",
            "goal": "implement thing",
            "blocked_by": ["t1"],
            "label": "implement thing",
        },
    ))
    snapshot = store.get_run_snapshot("run-1")
    assert snapshot is not None
    task = snapshot.tasks[0]
    assert task.blocked_by == ["t1"]
    assert task.label == "implement thing"


@pytest.mark.asyncio()
async def test_waiting_reason_enters_and_leaves_snapshot():
    """P1-3：waiting 事件写入 wait_reason，非 waiting 事件清除。"""
    store = SnapshotStore()
    await store.apply_event(make_event(
        run_id="run-1", seq=0, event_type="task.started", producer="test",
        entity={"task_id": "t1"},
    ))
    await store.apply_event(make_event(
        run_id="run-1", seq=0, event_type="task.waiting_approval", producer="test",
        entity={"task_id": "t1"},
        payload={"reason": "awaiting_subagent_approval", "wait_reason": "approval"},
    ))
    snapshot = store.get_run_snapshot("run-1")
    assert snapshot is not None
    assert snapshot.tasks[0].wait_reason == "approval"

    # step 事件不改写等待语义（不误清 wait_reason）。
    await store.apply_event(make_event(
        run_id="run-1", seq=0, event_type="task.step.started", producer="test",
        entity={"task_id": "t1", "step_id": "s1"},
    ))
    snapshot = store.get_run_snapshot("run-1")
    assert snapshot.tasks[0].wait_reason == "approval"

    await store.apply_event(make_event(
        run_id="run-1", seq=0, event_type="task.started", producer="test",
        entity={"task_id": "t1"},
        payload={"resumed_from": "waiting_approval"},
    ))
    snapshot = store.get_run_snapshot("run-1")
    assert snapshot.tasks[0].wait_reason is None


@pytest.mark.asyncio()
async def test_task_reported_is_observational_only():
    """P2-S：task.reported 只推进 seq/时间，不 bump revision、不清 wait_reason。"""
    store = SnapshotStore()
    await store.apply_event(make_event(
        run_id="run-1", seq=1, event_type="task.started", producer="test",
        entity={"task_id": "t1"},
    ))
    await store.apply_event(make_event(
        run_id="run-1", seq=2, event_type="task.waiting_approval", producer="test",
        entity={"task_id": "t1"},
        payload={"reason": "awaiting_approval", "wait_reason": "approval"},
    ))
    before = store.get_run_snapshot("run-1").tasks[0]
    revision_before = before.revision
    await store.apply_event(make_event(
        run_id="run-1", seq=3, event_type="task.reported", producer="test",
        entity={"task_id": "t1", "agent_id": "researcher"},
        payload={"summary": "已定位根因", "status": "partial"},
    ))
    after = store.get_run_snapshot("run-1").tasks[0]
    assert after.revision == revision_before
    assert after.wait_reason == "approval"
    assert after.status == "waiting_approval"
    assert store.get_run_snapshot("run-1").last_event_seq == 3


@pytest.mark.asyncio()
async def test_task_reported_for_unknown_task_does_not_create_ghost():
    """M3：乱序 task.reported（任务尚未建）不造幽灵任务。"""
    store = SnapshotStore()
    await store.apply_event(make_event(
        run_id="run-1", seq=1, event_type="task.reported", producer="test",
        entity={"task_id": "t-ghost", "agent_id": "researcher"},
        payload={"summary": "早到的汇报"},
    ))
    snapshot = store.get_run_snapshot("run-1")
    assert snapshot is not None
    assert snapshot.tasks == []
