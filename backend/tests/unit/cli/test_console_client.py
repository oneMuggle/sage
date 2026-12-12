"""Console HTTP 客户端测试（覆写传输层，不发真实请求）。"""
from __future__ import annotations

import pytest

from backend.cli.console_client import ConsoleClient, ConsoleClientError


class RecordingClient(ConsoleClient):
    def __init__(self, *, responses=None):
        super().__init__("http://127.0.0.1:9999/", "tok", timeout=3.0)
        self.calls = []
        self.responses = responses or {}

    def _request_json(self, method, path, body=None, *, timeout=None):
        self.calls.append((method, path, body))
        value = self.responses.get((method, path))
        if isinstance(value, Exception):
            raise value
        return value

    def _stream_lines(self, method, path, *, timeout=None):
        self.calls.append((method, path, None))
        return iter(self.responses.get((method, path), []))


def test_health_url_joins_without_double_slash():
    client = RecordingClient(responses={("GET", "/health"): {"status": "ok"}})
    assert client.health() == {"status": "ok"}
    assert client.calls == [("GET", "/health", None)]


def test_create_and_list_sessions():
    client = RecordingClient(
        responses={
            ("POST", "/api/v1/sessions"): {"id": "s1"},
            (
                "GET",
                "/api/v1/sessions?limit=5&offset=10",
            ): [{"id": "s1"}],
        }
    )
    assert client.create_session("标题")["id"] == "s1"
    assert client.list_sessions(limit=5, offset=10) == [{"id": "s1"}]
    assert client.calls[0] == ("POST", "/api/v1/sessions", {"title": "标题"})


def test_messages_and_model_paths_are_quoted():
    client = RecordingClient(
        responses={
            ("GET", "/api/v1/sessions/a%2Fb/messages?limit=20&offset=0"): [],
            ("GET", "/api/v1/sessions/a%2Fb/model"): {"model": None},
            ("PUT", "/api/v1/sessions/a%2Fb/model"): {"model": "m"},
        }
    )
    assert client.get_messages("a/b", limit=20) == []
    assert client.get_session_model("a/b") == {"model": None}
    assert client.set_session_model("a/b", "m") == {"model": "m"}
    assert client.calls[2] == (
        "PUT",
        "/api/v1/sessions/a%2Fb/model",
        {"model": "m"},
    )


def test_start_chat_stream_minimal_body_and_id():
    client = RecordingClient(
        responses={("POST", "/api/v1/chat/stream"): {"streamId": "st1"}}
    )
    assert client.start_chat_stream("s1", "hi") == "st1"
    assert client.calls[0] == (
        "POST",
        "/api/v1/chat/stream",
        {"session_id": "s1", "message": "hi"},
    )


def test_start_chat_stream_optional_fields():
    client = RecordingClient(
        responses={("POST", "/api/v1/chat/stream"): {"streamId": "st1"}}
    )
    client.start_chat_stream(
        "s1",
        "hi",
        agent_id="primary",
        model="m1",
        endpoint_id="ep",
        workspace_path="/w",
        client_message_id="abc12345",
        images=["data:image/png;base64,xx"],
        attachment_media_ids=["m1"],
    )
    body = client.calls[0][2]
    assert body["agent_id"] == "primary"
    assert body["model"] == "m1"
    assert body["endpoint_id"] == "ep"
    assert body["workspace_path"] == "/w"
    assert body["images"] == ["data:image/png;base64,xx"]
    assert body["attachment_media_ids"] == ["m1"]


def test_start_chat_stream_missing_id_raises():
    client = RecordingClient(responses={("POST", "/api/v1/chat/stream"): {}})
    with pytest.raises(ConsoleClientError):
        client.start_chat_stream("s1", "hi")


def test_stream_events_parses_ndjson_and_skips_garbage():
    lines = [
        '{"state": "content_delta", "content": "a"}',
        "not-json",
        "",
        '{"state": "done"}',
    ]
    client = RecordingClient(
        responses={("GET", "/api/v1/chat/stream/st1"): lines}
    )
    events = list(client.stream_events("st1"))
    assert [event["state"] for event in events] == ["content_delta", "done"]


def test_interrupt_includes_stream_id():
    client = RecordingClient(responses={("POST", "/api/v1/interrupt"): {"status": "ok"}})
    assert client.interrupt("st1") == {"status": "ok"}
    assert client.calls[0] == ("POST", "/api/v1/interrupt", {"stream_id": "st1"})


def test_permission_flow_bodies():
    client = RecordingClient(
        responses={
            ("GET", "/api/v1/permissions/pending"): [{"request_id": "p1"}],
            ("POST", "/api/v1/permissions/p1/answer"): {"ok": True},
        }
    )
    assert client.pending_permissions() == [{"request_id": "p1"}]
    assert client.answer_permission("p1", True) == {"ok": True}
    body = client.calls[1][2]
    assert body == {"approved": True, "remember": False, "reason": ""}

    client.answer_permission("p1", False, remember=True, reason="拒绝")
    body = client.calls[2][2]
    assert body["remember"] is True
    assert body["remember_duration"] == "permanent"
    assert body["reason"] == "拒绝"


def test_question_flow_body():
    client = RecordingClient(
        responses={("POST", "/api/v1/questions/q1/answer"): {"ok": True}}
    )
    assert client.answer_question("q1", ["A", "B"], custom="其它") == {"ok": True}
    assert client.calls[0] == (
        "POST",
        "/api/v1/questions/q1/answer",
        {"answers": ["A", "B"], "custom": "其它"},
    )


def test_skills_and_jobs_paths():
    client = RecordingClient(
        responses={
            ("GET", "/api/v1/skills?session_id=s1"): [{"name": "x"}],
            ("POST", "/api/v1/skills/x/execute?session_id=s1"): {"success": True},
            ("GET", "/api/v1/jobs?owner=s1"): {"jobs": [{"job_id": "j1"}]},
            ("POST", "/api/v1/jobs/j1/cancel"): {"cancelled": True},
            ("POST", "/api/v1/sessions/s1/compact"): {"ok": True},
        }
    )
    assert client.list_skills(session_id="s1") == [{"name": "x"}]
    assert client.execute_skill("x", session_id="s1") == {"success": True}
    assert client.list_jobs(owner="s1") == [{"job_id": "j1"}]
    assert client.cancel_job("j1") == {"cancelled": True}
    assert client.compact_session("s1") == {"ok": True}
    assert client.calls[1] == (
        "POST",
        "/api/v1/skills/x/execute?session_id=s1",
        {"action": "", "args": {}},
    )


def test_client_error_carries_status():
    client = RecordingClient(
        responses={
            ("GET", "/api/v1/sessions?limit=1&offset=0"): ConsoleClientError(
                "HTTP 401: 未授权", status=401
            )
        }
    )
    with pytest.raises(ConsoleClientError) as excinfo:
        client.list_sessions(limit=1)
    assert excinfo.value.status == 401
