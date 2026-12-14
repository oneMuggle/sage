"""slash 命令分发测试。"""
from __future__ import annotations

import io
from types import SimpleNamespace

from backend.cli.console_commands import HELP_TEXT, dispatch_command


class FakeApp:
    def __init__(self, interactive=True):
        self.out = io.StringIO()
        self.interactive = interactive
        self.verbose = False
        self.renderer = SimpleNamespace(
            verbose=False, markdown=True, set_markdown=self._set_markdown
        )
        self.calls = []

    def _set_markdown(self, enabled):
        self.renderer.markdown = enabled
        self.calls.append(("markdown", enabled))

    def say(self, text=""):
        self.calls.append(("say", text))

    def new_session(self, title=None):
        self.calls.append(("new_session", title))

    def list_sessions(self):
        self.calls.append(("list_sessions",))

    def resume_session(self, session_id):
        self.calls.append(("resume_session", session_id))

    def show_or_set_model(self, model=None):
        self.calls.append(("model", model))

    def status(self):
        self.calls.append(("status",))

    def doctor(self, *, fix=False, dry_run=False, explain=False):
        self.calls.append(("doctor", fix, dry_run, explain))

    def agent_repair(self, symptom=None):
        self.calls.append(("agent_repair", symptom))

    def compact(self):
        self.calls.append(("compact",))

    def skills(self, args):
        self.calls.append(("skills", list(args)))

    def jobs(self, args):
        self.calls.append(("jobs", list(args)))

    def support(self):
        self.calls.append(("support",))

    def rescue(self):
        self.calls.append(("rescue",))


def test_help_and_exit():
    app = FakeApp()
    assert dispatch_command(app, "/help") is False
    assert ("say", HELP_TEXT) in app.calls
    assert dispatch_command(app, "/exit") is True
    assert dispatch_command(app, "/q") is True


def test_new_sessions_resume_model():
    app = FakeApp()
    dispatch_command(app, "/new 我的会话")
    dispatch_command(app, "/sessions")
    dispatch_command(app, "/resume abc")
    dispatch_command(app, "/resume")
    dispatch_command(app, "/model")
    dispatch_command(app, "/model gpt-x")

    assert ("new_session", "我的会话") in app.calls
    assert ("list_sessions",) in app.calls
    assert ("resume_session", "abc") in app.calls
    assert ("model", None) in app.calls
    assert ("model", "gpt-x") in app.calls


def test_doctor_and_compact_and_status():
    app = FakeApp()
    dispatch_command(app, "/doctor")
    dispatch_command(app, "/doctor fix")
    dispatch_command(app, "/doctor dry-run")
    dispatch_command(app, "/compact")
    dispatch_command(app, "/status")

    assert ("doctor", False, False, False) in app.calls
    assert ("doctor", True, False, False) in app.calls
    assert ("doctor", False, True, False) in app.calls
    dispatch_command(app, "/doctor explain")
    assert ("doctor", False, False, True) in app.calls
    assert ("compact",) in app.calls
    assert ("status",) in app.calls


def test_markdown_toggle():
    app = FakeApp()
    dispatch_command(app, "/markdown off")
    assert ("markdown", False) in app.calls
    assert app.renderer.markdown is False
    dispatch_command(app, "/markdown on")
    assert app.renderer.markdown is True
    dispatch_command(app, "/markdown")
    assert any(
        call[0] == "say" and "markdown: on" in call[1] for call in app.calls
    )


def test_agent_repair_commands():
    app = FakeApp()
    dispatch_command(app, "/doctor agent")
    assert ("agent_repair", None) in app.calls
    dispatch_command(app, "/fix agent 界面白屏")
    assert ("agent_repair", "界面白屏") in app.calls
    dispatch_command(app, "/fix")
    assert any("用法" in call[1] for call in app.calls if call[0] == "say")


def test_skills_jobs_support_rescue_web():
    app = FakeApp()
    dispatch_command(app, "/skills")
    dispatch_command(app, "/skills run demo")
    dispatch_command(app, "/jobs")
    dispatch_command(app, "/jobs cancel j1")
    dispatch_command(app, "/support")
    dispatch_command(app, "/rescue")
    dispatch_command(app, "/web")

    assert ("skills", ["run", "demo"]) in app.calls
    assert ("jobs", ["cancel", "j1"]) in app.calls
    assert ("support",) in app.calls
    assert ("rescue",) in app.calls
    assert any(call[0] == "say" and "sage web" in call[1] for call in app.calls)


def test_verbose_toggle_and_unknown_command():
    app = FakeApp()
    dispatch_command(app, "/verbose on")
    assert app.verbose is True
    assert app.renderer.verbose is True
    dispatch_command(app, "/verbose off")
    assert app.verbose is False

    dispatch_command(app, "/nope")
    assert any("未知命令" in call[1] for call in app.calls if call[0] == "say")


def test_empty_command_and_clear():
    app = FakeApp()
    dispatch_command(app, "/")
    assert any("空命令" in call[1] for call in app.calls if call[0] == "say")

    dispatch_command(app, "/clear")
    assert app.out.getvalue() == "\x1b[2J\x1b[H"


def test_clear_non_interactive():
    app = FakeApp(interactive=False)
    dispatch_command(app, "/clear")
    assert any("非交互模式" in call[1] for call in app.calls if call[0] == "say")
