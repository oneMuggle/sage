"""Adapters from legacy lane lifecycle events to canonical RunEvent.

2026-12-07：lane 生命周期事件改走 **lane 域**（``lane.*``）而非 ``task.*``——
ChatDispatcher 已经发布过 task 域的生命周期事件，若 lane 侧再投影一份，
同一条任务会出现两条生命周期，前端还会凭空多出任务实体（幽灵任务）。

canonical task_id 取 ``lane.metadata["task_id"]``（回退 ``lane.task_id``），
保证与 dispatcher 侧的 ``state.task_id``（t1..tN）一致——lane 内部的 task_id 是
lane 空间（``task-t1``），不是任务空间的。
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, Optional

from backend.domain.orch_events import LaneEventType, RunEvent, make_event
from backend.orchestration.events import EventProvenance, LaneEvent
from backend.orchestration.models import Lane

#: lane 事件 → canonical 事件类型。**不复用 task.* 域**（避免与 dispatcher 重复）。
_LANE_EVENT_TYPES = {
    LaneEvent.READY: LaneEventType.LANE_READY.value,
    LaneEvent.RUNNING: LaneEventType.LANE_RUNNING.value,
    LaneEvent.SUCCEEDED: LaneEventType.LANE_SUCCEEDED.value,
    LaneEvent.FAILED: LaneEventType.LANE_FAILED.value,
    LaneEvent.STOPPED: LaneEventType.LANE_STOPPED.value,
}

#: 未单独映射的 lane 事件（review/acceptance/tdd 等）统一落到 progress。
_FALLBACK_EVENT_TYPE = LaneEventType.LANE_PROGRESS.value


class RunEventSink:
    """Protocol-like base for the async canonical event publisher."""

    async def publish(self, event: RunEvent) -> RunEvent:
        raise NotImplementedError


class CallbackRunEventSink(RunEventSink):
    """把 canonical 事件转交给一个 async 发布回调。"""

    def __init__(self, publish_event: Callable[[RunEvent], Awaitable[None]]) -> None:
        self._publish_event = publish_event

    async def publish(self, event: RunEvent) -> RunEvent:
        await self._publish_event(event)
        return event


def build_run_event_sink(
    publish_event: Optional[Callable[[RunEvent], Awaitable[None]]],
) -> Optional[RunEventSink]:
    """构造 sink；没有发布回调时返回 ``None``（执行器据此跳过 canonical 发布）。"""
    if publish_event is None:
        return None
    return CallbackRunEventSink(publish_event)


def canonical_task_id(lane: Lane) -> str:
    """lane → 任务空间 id：优先 ``metadata["task_id"]``，回退 ``lane.task_id``。"""
    metadata = getattr(lane, "metadata", None) or {}
    task_id = metadata.get("task_id")
    return str(task_id) if task_id else lane.task_id


def lane_event_to_run_event(
    *,
    run_id: str,
    lane: Lane,
    event: LaneEvent,
    provenance: EventProvenance,
    metadata: Optional[Dict[str, Any]] = None,
    producer_generation: int = 0,
) -> RunEvent:
    """Translate one legacy lane event without changing lane state."""
    metadata = dict(metadata or {})
    event_type = _LANE_EVENT_TYPES.get(event, _FALLBACK_EVENT_TYPE)
    if event == LaneEvent.RUNNING and provenance == EventProvenance.RETRY:
        event_type = LaneEventType.LANE_RETRYING.value
    payload = {"provenance": provenance.value, **metadata}
    if event == LaneEvent.SUCCEEDED:
        payload.setdefault("output_preview", metadata.get("output_preview"))
    return make_event(
        run_id=run_id,
        seq=0,
        event_type=event_type,
        producer="lane-executor",
        producer_generation=producer_generation,
        entity={
            "task_id": canonical_task_id(lane),
            "lane_id": lane.lane_id,
            "agent_id": lane.agent_id,
        },
        payload=payload,
    )


__all__ = [
    "CallbackRunEventSink",
    "RunEventSink",
    "build_run_event_sink",
    "canonical_task_id",
    "lane_event_to_run_event",
]
