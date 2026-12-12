"""ConsoleApp / REPL 行为测试（fake client，无网络）。"""
from __future__ import annotations

import io

from backend.cli.console_repl import ConsoleApp


class FakeClient:
    base_url = "http://127.0.0.1:9999"
    token = "tok"

    def __init__(self, events=None):
        self.events = list(events or [])
        self.calls = []
        self.answers = []

    def create_session(self, title="x"):
        self.calls.append(("create_session", title))
        return {"id": "s1"}

    def start_chat_stream(self, session_id, message, *, agent_id=None, **kwargs):
        self.calls.append(("chat", session_id, message, agent_id))
        return "st1"

    def stream_events(self, stream_id):
        self.calls.append(("stream", stream_id))
        yield from self.events

    def interrupt(self, stream_id=None):
        self.calls.append(("interrupt", stream_id))
        return {}

    def pending_permissions(self):
        return []

    def pending_questions(self):
        return []

    def answer_permission(self, request_id, approved, **kwargs):
        self.answers.append(("permission", request_id, approved, kwargs))
        return {"ok": True}

    def answer_question(self, request_id, answers, *, custom=None):
        self.answers.append(("question", request_id, list(answers), custom))
        return {"ok": True}

    def health(self):
        return {"status": "ok", "pid": 1, "buildId": "b"}

    def get_session_model(self, session_id):
        return {"model": "m1"}

    def set_session_model(self, session_id, model):
        return {"model": model}

    def list_sessions(self, **kwargs):
        return [{"id": "s1", "title": "t", "message_count": 2, "updated_at": "now"}]

    def get_messages(self, session_id, **kwargs):
        return [{"role": "user", "content": "hi"}]

    def compact_session(self, session_id):
        return {"ok": True, "compacted": False}

    def list_skills(self, **kwargs):
        return [{"name": "sk", "enabled": True, "description": "d"}]

    def execute_skill(self, name, **kwargs):
        return {"success": True}

    def list_jobs(self, **kwargs):
        return [{"job_id": "j1", "status": "running", "owner": "s1"}]

    def cancel_job(self, job_id):
        return {"cancelled": True}


class Script:
    def __init__(self, lines):
        self.lines = list(lines)

    def __call__(self):
        if not self.lines:
            raise EOFError
        return self.lines.pop(0)


def _app(events=None, *, interactive=True, input_lines=None, json_events=False):
    out = io.StringIO()
    client = FakeClient(events)
    app = ConsoleApp(
        client,
        output=out,
        input_fn=Script(input_lines or []),
        interactive=interactive,
        session_id="s1",
        json_events=json_events,
    )
    return app, client, out


def test_send_message_streams_content_and_returns_ok():
    events = [
        {"state": "content_delta", "content": "你好"},
        {"state": "done", "generation_stats": {"total_tokens": 3}},
    ]
    app, client, out = _app(events)

    assert app.send_message("hi") == 0
    assert "你好" in out.getvalue()
    assert "[完成" in out.getvalue()
    assert ("chat", "s1", "hi", None) in client.calls


def test_send_message_creates_session_when_missing():
    app, client, _out = _app([{"state": "done"}], interactive=False)
    app.session_id = None
    assert app.send_message("hi") == 0
    assert ("create_session", "终端会话") in client.calls


def test_failed_stream_returns_1():
    app, _client, out = _app([{"state": "failed", "error": {"message": "boom"}}])
    assert app.send_message("hi") == 1
    assert "[失败] boom" in out.getvalue()


def test_permission_approved_via_input():
    payload = {"request_id": "p1", "tool_name": "terminal", "risk": "high", "message": "执行命令"}
    events = [
        {"state": "permission_request", "permission_request": payload},
        {"state": "done"},
    ]
    app, client, out = _app(events, input_lines=["y"])

    assert app.send_message("hi") == 0
    assert "[工具审批] terminal" in out.getvalue()
    assert client.answers[0][0] == "permission"
    assert client.answers[0][2] is True
    assert client.answers[0][3]["remember"] is False


def test_permission_remember_session():
    payload = {"request_id": "p1", "tool_name": "terminal", "risk": "high"}
    events = [
        {"state": "permission_request", "permission_request": payload},
        {"state": "done"},
    ]
    app, client, _out = _app(events, input_lines=["a"])

    app.send_message("hi")
    _kind, _rid, approved, kwargs = client.answers[0]
    assert approved is True
    assert kwargs["remember"] is True
    assert kwargs["remember_duration"] == "session"


def test_permission_non_interactive_auto_denies():
    payload = {"request_id": "p1", "tool_name": "terminal", "risk": "high"}
    events = [
        {"state": "permission_request", "permission_request": payload},
        {"state": "done"},
    ]
    app, client, out = _app(events, interactive=False)

    app.send_message("hi")
    _kind, _rid, approved, kwargs = client.answers[0]
    assert approved is False
    assert "非交互模式" in kwargs["reason"]
    assert "已拒绝" in out.getvalue()


def test_question_numbered_choice():
    payload = {
        "request_id": "q1",
        "question": "选哪个？",
        "options": [{"label": "A"}, {"label": "B"}],
        "multi_select": False,
    }
    events = [
        {"state": "ask_user_question", "user_question": payload},
        {"state": "done"},
    ]
    app, client, out = _app(events, input_lines=["2"])

    app.send_message("hi")
    assert "[提问] 选哪个？" in out.getvalue()
    assert client.answers[0] == ("question", "q1", ["B"], None)


def test_question_custom_text():
    payload = {"request_id": "q1", "question": "怎么改？", "options": []}
    events = [
        {"state": "ask_user_question", "user_question": payload},
        {"state": "done"},
    ]
    app, client, _out = _app(events, input_lines=["自定义回答"])

    app.send_message("hi")
    assert client.answers[0] == ("question", "q1", [], "自定义回答")


def test_question_non_interactive_answers_empty():
    payload = {"request_id": "q1", "question": "怎么改？", "options": []}
    events = [
        {"state": "ask_user_question", "user_question": payload},
        {"state": "done"},
    ]
    app, client, _out = _app(events, interactive=False)

    app.send_message("hi")
    assert client.answers[0] == ("question", "q1", [], None)


def test_json_mode_emits_ndjson_and_auto_denies():
    payload = {"request_id": "p1", "tool_name": "terminal"}
    events = [
        {"state": "content_delta", "content": "a"},
        {"state": "permission_request", "permission_request": payload},
        {"state": "done"},
    ]
    app, client, out = _app(events, interactive=False, json_events=True)

    assert app.send_message("hi") == 0
    assert '"state": "content_delta"' in out.getvalue()
    assert client.answers[0][2] is False


def test_drain_pending_answers_requests():
    app, client, out = _app(interactive=False)
    client.pending_permissions = lambda: [
        {"request_id": "p1", "tool_name": "terminal", "risk": "high"}
    ]
    client.pending_questions = lambda: [
        {"request_id": "q1", "question": "继续？", "options": []}
    ]

    app.drain_pending()

    kinds = [answer[0] for answer in client.answers]
    assert kinds == ["permission", "question"]
    assert "工具审批" in out.getvalue()
    assert "提问" in out.getvalue()


def test_run_exits_on_eof():
    app, _client, out = _app(input_lines=[])
    assert app.run() == 0
    assert "再见" in out.getvalue()


def test_run_dispatches_slash_command():
    app, _client, out = _app(input_lines=["/help"])
    assert app.run() == 0
    assert "可用命令" in out.getvalue()


def test_non_interactive_run_does_not_write_history(tmp_path):
    app, _client, _out = _app(input_lines=[], interactive=False)
    app.history_path = tmp_path / "console-history"
    assert app.run() == 0
    assert not app.history_path.exists()


def test_status_and_model_and_compact():
    app, _client, out = _app()
    app.status()
    app.show_or_set_model()
    app.show_or_set_model("m2")
    app.compact()
    text = out.getvalue()
    assert "后端:" in text
    assert "会话模型: m1" in text
    assert '"compacted"' in text


def test_skills_jobs_and_sessions():
    app, _client, out = _app()
    app.skills([])
    app.jobs([])
    app.list_sessions()
    app.resume_session("s1")
    text = out.getvalue()
    assert "[*] sk" in text
    assert "j1" in text
    assert "s1" in text
    assert "已恢复会话" in text
