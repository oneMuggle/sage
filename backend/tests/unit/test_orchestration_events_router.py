"""M11 —— SSE 进度推送路由测试。"""

from __future__ import annotations

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import orch_run_control
from backend.api.orchestration_events_router import _sse_frame, router
from backend.domain.orch_events import make_event


class _FakeSubscription:
    def __init__(self, events):
        self._events = list(events)
        self._index = 0
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._index >= len(self._events):
            raise StopAsyncIteration
        event = self._events[self._index]
        self._index += 1
        return event

    async def close(self):
        self.closed = True


class _FakeHub:
    def __init__(self, events):
        self.events = events
        self.calls = []

    async def subscribe(self, run_id, after_seq=0):
        self.calls.append((run_id, after_seq))
        return _FakeSubscription(self.events)


def _client():
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _event(seq: int, event_type: str = "task.created", run_id: str = "run-1"):
    return make_event(
        run_id=run_id,
        seq=seq,
        event_type=event_type,
        producer="test",
        entity={"task_id": "t1"},
        payload={"note": "中文内容"},
    )


def test_sse_frame_has_id_event_data_and_blank_line():
    frame = _sse_frame(_event(7, "run.started"))
    assert frame.startswith("id: 7\nevent: run.started\ndata: ")
    assert frame.endswith("\n\n")
    body = frame.split("data: ", 1)[1].rstrip("\n")
    parsed = json.loads(body)
    assert parsed["run_id"] == "run-1"
    assert parsed["seq"] == 7
    assert parsed["event_type"] == "run.started"


def test_stream_replays_events_as_sse_frames(monkeypatch):
    hub = _FakeHub([_event(1), _event(2, "task.step.started")])
    monkeypatch.setattr(orch_run_control, "_event_hub", hub)

    resp = _client().get("/orchestration/runs/run-1/events")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert "id: 1\nevent: task.created\ndata: " in resp.text
    assert "id: 2\nevent: task.step.started\ndata: " in resp.text
    assert hub.calls == [("run-1", 0)]


def test_stream_forwards_after_seq(monkeypatch):
    hub = _FakeHub([])
    monkeypatch.setattr(orch_run_control, "_event_hub", hub)

    resp = _client().get(
        "/orchestration/runs/run-1/events", params={"after_seq": 42}
    )

    assert resp.status_code == 200
    assert hub.calls == [("run-1", 42)]


def test_stream_reports_not_initialized_when_hub_missing(monkeypatch):
    monkeypatch.setattr(orch_run_control, "_event_hub", None)

    resp = _client().get("/orchestration/runs/run-1/events")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert "event: error" in resp.text
    assert json.loads(resp.text.split("data: ", 1)[1].strip()) == {
        "error": "not_initialized"
    }
