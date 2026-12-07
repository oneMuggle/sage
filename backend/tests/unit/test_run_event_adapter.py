"""Tests for the lane-event → canonical RunEvent adapter.

lane 生命周期事件走 **lane 域事件类型**（``lane.*``），与 chat dispatcher 已发的
``task.*`` 生命周期事件不重叠（否则同一任务会出现两条生命周期 + 幽灵任务实体）。
canonical task_id 取 ``lane.metadata["task_id"]``（回退 ``lane.task_id``），
保证与 dispatcher 侧 ``state.task_id``（t1..tN）一致。
"""

from __future__ import annotations

import pytest

from backend.domain.orch_events import LaneEventType
from backend.orchestration.events import EventProvenance, LaneEvent
from backend.orchestration.models import Lane, LaneStatus
from backend.orchestration.run_event_adapter import (
    build_run_event_sink,
    canonical_task_id,
    lane_event_to_run_event,
)


def _lane(
    task_id: str = "task-1",
    agent_id: str = "agent-a",
    metadata=None,
) -> Lane:
    return Lane(
        lane_id="lane-1",
        task_id=task_id,
        agent_id=agent_id,
        status=LaneStatus.CREATED,
        metadata=metadata if metadata is not None else {},
    )


def test_ready_maps_to_lane_ready():
    event = lane_event_to_run_event(
        run_id="run-1",
        lane=_lane(),
        event=LaneEvent.READY,
        provenance=EventProvenance.LIVE_LANE,
        metadata={"agent_id": "agent-a"},
    )
    assert event.event_type == LaneEventType.LANE_READY.value
    assert event.run_id == "run-1"
    assert event.entity == {
        "task_id": "task-1",
        "lane_id": "lane-1",
        "agent_id": "agent-a",
    }
    assert event.payload["provenance"] == "LiveLane"
    assert event.payload["agent_id"] == "agent-a"
    assert event.seq == 0  # caller (EventHub) assigns the real seq
    assert event.producer == "lane-executor"


def test_lane_events_do_not_reuse_task_domain():
    """lane 事件不得复用 task.* —— 否则与 dispatcher 的 task 生命周期重复。"""
    for lane_event, expected in (
        (LaneEvent.READY, LaneEventType.LANE_READY.value),
        (LaneEvent.RUNNING, LaneEventType.LANE_RUNNING.value),
        (LaneEvent.SUCCEEDED, LaneEventType.LANE_SUCCEEDED.value),
        (LaneEvent.FAILED, LaneEventType.LANE_FAILED.value),
        (LaneEvent.STOPPED, LaneEventType.LANE_STOPPED.value),
    ):
        event = lane_event_to_run_event(
            run_id="run-1",
            lane=_lane(),
            event=lane_event,
            provenance=EventProvenance.LIVE_LANE,
        )
        assert event.event_type == expected
        assert not event.event_type.startswith("task.")


def test_running_live_lane_maps_to_lane_running():
    event = lane_event_to_run_event(
        run_id="run-1",
        lane=_lane(),
        event=LaneEvent.RUNNING,
        provenance=EventProvenance.LIVE_LANE,
    )
    assert event.event_type == LaneEventType.LANE_RUNNING.value


def test_running_retry_maps_to_lane_retrying():
    event = lane_event_to_run_event(
        run_id="run-1",
        lane=_lane(),
        event=LaneEvent.RUNNING,
        provenance=EventProvenance.RETRY,
        metadata={"retry_count": 2, "error": "timeout"},
    )
    assert event.event_type == LaneEventType.LANE_RETRYING.value
    assert event.payload["retry_count"] == 2
    assert event.payload["error"] == "timeout"


def test_succeeded_maps_to_lane_succeeded():
    event = lane_event_to_run_event(
        run_id="run-1",
        lane=_lane(),
        event=LaneEvent.SUCCEEDED,
        provenance=EventProvenance.LIVE_LANE,
        metadata={"output_preview": "short summary"},
    )
    assert event.event_type == LaneEventType.LANE_SUCCEEDED.value
    assert event.payload["output_preview"] == "short summary"


def test_failed_maps_to_lane_failed():
    event = lane_event_to_run_event(
        run_id="run-1",
        lane=_lane(),
        event=LaneEvent.FAILED,
        provenance=EventProvenance.LIVE_LANE,
        metadata={"error": "boom", "error_code": "TASK_NOT_FOUND"},
    )
    assert event.event_type == LaneEventType.LANE_FAILED.value
    assert event.payload["error"] == "boom"
    assert event.payload["error_code"] == "TASK_NOT_FOUND"


def test_stopped_maps_to_lane_stopped():
    event = lane_event_to_run_event(
        run_id="run-1",
        lane=_lane(),
        event=LaneEvent.STOPPED,
        provenance=EventProvenance.MANUAL,
        metadata={"reason": "user_cancelled"},
    )
    assert event.event_type == LaneEventType.LANE_STOPPED.value
    assert event.payload["reason"] == "user_cancelled"


def test_unknown_lane_event_falls_back_to_lane_progress():
    event = lane_event_to_run_event(
        run_id="run-1",
        lane=_lane(),
        event=LaneEvent.REVIEW_SUBMITTED,
        provenance=EventProvenance.LIVE_LANE,
    )
    assert event.event_type == LaneEventType.LANE_PROGRESS.value


def test_canonical_task_id_prefers_metadata():
    """lane 空间的 task_id 是 "task-t1"；canonical 是 metadata 里的 "t1"。"""
    lane = _lane(task_id="task-t1", metadata={"task_id": "t1"})
    assert canonical_task_id(lane) == "t1"
    event = lane_event_to_run_event(
        run_id="run-1",
        lane=lane,
        event=LaneEvent.READY,
        provenance=EventProvenance.LIVE_LANE,
    )
    assert event.entity["task_id"] == "t1"


def test_canonical_task_id_falls_back_to_lane_task_id():
    lane = _lane(task_id="task-t1")
    assert canonical_task_id(lane) == "task-t1"


def test_canonical_task_id_ignores_empty_metadata_value():
    lane = _lane(task_id="task-t1", metadata={"task_id": ""})
    assert canonical_task_id(lane) == "task-t1"


def test_producer_generation_propagates():
    event = lane_event_to_run_event(
        run_id="run-1",
        lane=_lane(),
        event=LaneEvent.READY,
        provenance=EventProvenance.LIVE_LANE,
        producer_generation=7,
    )
    assert event.producer_generation == 7


def test_metadata_is_copied_not_mutated():
    original = {"agent_id": "agent-a"}
    lane_event_to_run_event(
        run_id="run-1",
        lane=_lane(),
        event=LaneEvent.SUCCEEDED,
        provenance=EventProvenance.LIVE_LANE,
        metadata=original,
    )
    # Original must remain unchanged even though adapter inserts output_preview.
    assert set(original.keys()) == {"agent_id"}


def test_build_run_event_sink_without_publisher_is_none():
    assert build_run_event_sink(None) is None


@pytest.mark.asyncio()
async def test_build_run_event_sink_publishes_event():
    published = []

    async def _publish(event):
        published.append(event)

    sink = build_run_event_sink(_publish)
    assert sink is not None
    event = lane_event_to_run_event(
        run_id="run-1",
        lane=_lane(),
        event=LaneEvent.READY,
        provenance=EventProvenance.LIVE_LANE,
    )
    returned = await sink.publish(event)
    assert returned is event
    assert published == [event]
