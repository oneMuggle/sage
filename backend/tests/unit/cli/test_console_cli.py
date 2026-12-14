"""Console CLI 入口测试（parser + 子命令委托）。"""
from __future__ import annotations

import pytest

from backend.cli import console
from backend.cli.console_server import ServerHandle, ServerStartError


class FakeManager:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True


class FakeClient:
    base_url = "http://127.0.0.1:9999"
    token = "tok"

    def __init__(self, events=None):
        self.events = list(events or [])
        self.calls = []

    def create_session(self, title="x"):
        return {"id": "s1"}

    def start_chat_stream(self, session_id, message, *, agent_id=None, **kwargs):
        self.calls.append(("chat", session_id, message))
        return "st1"

    def stream_events(self, stream_id):
        yield from self.events

    def set_session_model(self, session_id, model):
        self.calls.append(("model", model))
        return {"model": model}

    def list_sessions(self, **kwargs):
        return [{"id": "s1", "title": "t", "message_count": 0, "updated_at": "now"}]

    def get_messages(self, session_id, **kwargs):
        return []

    def pending_permissions(self):
        return []

    def pending_questions(self):
        return []


def test_parser_defaults_and_chat():
    parser = console.build_parser()
    assert parser.parse_args([]).command is None
    chat = parser.parse_args(["chat", "hello", "world"])
    assert chat.command == "chat"
    assert chat.message == ["hello", "world"]
    assert chat.json is False
    assert chat.session is None


def test_parser_doctor_and_fix_flags():
    parser = console.build_parser()
    doctor = parser.parse_args(["doctor", "--fix", "--dry-run", "--json", "--yes"])
    assert doctor.command == "doctor"
    assert doctor.fix is True
    assert doctor.dry_run is True
    assert doctor.as_json is True
    assert doctor.yes is True

    explain = parser.parse_args(["doctor", "--explain"])
    assert explain.explain is True

    fix = parser.parse_args(["fix", "--yes"])
    assert fix.command == "fix"
    assert fix.yes is True


def test_parser_no_markdown_flag():
    parser = console.build_parser()
    assert parser.parse_args(["--no-markdown"]).no_markdown is True
    assert parser.parse_args([]).no_markdown is False


def test_parser_agent_flags():
    parser = console.build_parser()
    doctor_agent = parser.parse_args(["doctor", "--agent"])
    assert doctor_agent.agent is True

    fix_agent = parser.parse_args(["fix", "--agent", "界面白屏"])
    assert fix_agent.agent is True
    assert fix_agent.symptom == ["界面白屏"]


def test_parser_sessions_and_global_flags():
    parser = console.build_parser()
    sessions = parser.parse_args(["sessions"])
    assert sessions.action == "list"
    resume = parser.parse_args(["sessions", "resume", "abc"])
    assert resume.action == "resume"
    assert resume.session_id == "abc"

    global_args = parser.parse_args(["--port", "9100", "--session", "s1", "--verbose"])
    assert global_args.port == 9100
    assert global_args.session == "s1"
    assert global_args.verbose is True


def test_main_doctor_delegates(monkeypatch):
    captured = {}

    def fake_run(**kwargs):
        captured.update(kwargs)
        return 7

    monkeypatch.setattr(console, "run_doctor_with_fix", fake_run)
    assert console.main(["doctor", "--fix", "--explain", "--yes"]) == 7
    assert captured["fix"] is True
    assert captured["yes"] is True
    assert captured["explain"] is True
    assert callable(captured["start_backend"])


def test_main_chat_json(monkeypatch, capsys):
    manager = FakeManager()
    client = FakeClient(
        events=[
            {"state": "content_delta", "content": "hi"},
            {"state": "done"},
        ]
    )
    monkeypatch.setattr(console, "_client_for", lambda args: (manager, client))

    assert console.main(["chat", "--json", "hello"]) == 0
    out = capsys.readouterr().out
    assert '"state": "content_delta"' in out
    assert manager.stopped is True


def test_main_sessions_list(monkeypatch, capsys):
    manager = FakeManager()
    client = FakeClient()
    monkeypatch.setattr(console, "_client_for", lambda args: (manager, client))

    assert console.main(["sessions"]) == 0
    out = capsys.readouterr().out
    assert "s1" in out
    assert manager.stopped is True


def test_main_sessions_resume_requires_id(monkeypatch, capsys):
    manager = FakeManager()
    monkeypatch.setattr(console, "_client_for", lambda args: (manager, FakeClient()))
    assert console.main(["sessions", "resume"]) == 2
    assert "用法" in capsys.readouterr().out


def test_client_for_attach_requires_token(monkeypatch):
    monkeypatch.delenv("SAGE_LOCAL_AUTH_TOKEN", raising=False)
    args = console.build_parser().parse_args(["--attach-url", "http://127.0.0.1:8765"])
    with pytest.raises(ServerStartError):
        console._client_for(args)


def test_start_backend_action_reports_failure(monkeypatch):
    class FailingManager:
        def __init__(self, **kwargs):
            pass

        def start(self, port=None):
            raise ServerStartError("boom")

    monkeypatch.setattr(console, "ServerManager", FailingManager)
    outcome = console._start_backend_action(9100)
    assert outcome["ok"] is False
    assert "boom" in outcome["error"]


def test_start_backend_action_reports_success(monkeypatch):
    class FakeServerManager:
        def __init__(self, **kwargs):
            pass

        def start(self, port=None):
            return ServerHandle(
                port=9100, token="t", base_url="http://127.0.0.1:9100", pid=42
            )

    monkeypatch.setattr(console, "ServerManager", FakeServerManager)
    outcome = console._start_backend_action()
    assert outcome == {"ok": True, "port": 9100, "pid": 42, "attached": False}


def test_main_doctor_agent_wiring(monkeypatch):
    manager = FakeManager()
    client = FakeClient(events=[{"state": "done"}])
    calls = []

    class FakeApp:
        def __init__(self, *args, **kwargs):
            pass

        def agent_repair(self):
            calls.append("agent_repair")
            return 0

    monkeypatch.setattr(console, "_client_for", lambda args: (manager, client))
    monkeypatch.setattr(console, "ConsoleApp", FakeApp)

    assert console.main(["doctor", "--agent"]) == 0
    assert calls == ["agent_repair"]
    assert manager.stopped is True


def test_main_doctor_agent_falls_back_when_backend_fails(monkeypatch, capsys):
    def fail_client(args):
        raise ServerStartError("backend down")

    monkeypatch.setattr(console, "_client_for", fail_client)
    monkeypatch.setattr(console, "run_doctor_with_fix", lambda **kwargs: 5)

    assert console.main(["doctor", "--agent"]) == 5
    assert "回退确定性解释" in capsys.readouterr().out
