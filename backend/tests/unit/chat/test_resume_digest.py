"""会话续接摘要（2026-12-25 第二轮 M6）单测。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from backend.chat import resume_digest as rd

pytestmark = pytest.mark.unit


def _user(content: str):
    return SimpleNamespace(role="user", content=content, tool_calls=None)


def _assistant(content: str = "", calls=None):
    return SimpleNamespace(
        role="assistant",
        content=content,
        tool_calls=json.dumps(calls, ensure_ascii=False) if calls else None,
    )


def _tool_call(name: str, args: dict):
    return {"id": "call_1", "name": name, "args": args, "result": "{}"}


def test_capture_run_state_returns_failed_with_error(monkeypatch):
    from backend.data.session_repo import SessionRepository

    monkeypatch.setattr(
        SessionRepository,
        "get",
        lambda self, sid: SimpleNamespace(
            run_status="failed", last_error="应用重启，运行中断"
        ),
    )
    state = rd.capture_run_state("s1")
    assert state == {"run_status": "failed", "last_error": "应用重启，运行中断"}


def test_capture_run_state_none_for_completed_or_missing(monkeypatch):
    from backend.data.session_repo import SessionRepository

    monkeypatch.setattr(
        SessionRepository,
        "get",
        lambda self, sid: SimpleNamespace(run_status="completed", last_error=None),
    )
    assert rd.capture_run_state("s1") is None

    monkeypatch.setattr(SessionRepository, "get", lambda self, sid: None)
    assert rd.capture_run_state("s1") is None
    assert rd.capture_run_state(None) is None


def test_capture_run_state_fails_open_on_exception(monkeypatch):
    from backend.data.session_repo import SessionRepository

    def _boom(self, sid):
        raise RuntimeError("db down")

    monkeypatch.setattr(SessionRepository, "get", _boom)
    assert rd.capture_run_state("s1") is None


def test_build_resume_digest_none_without_signals():
    msgs = [
        _user("帮我看看这个文件"),
        _assistant(content="好的，已查看"),
    ]
    assert rd.build_resume_digest("s1", None, messages=msgs) is None


def test_build_resume_digest_interrupted_and_files():
    msgs = [
        _user("校验第五章并生成文档"),
        _assistant(
            calls=[
                _tool_call("write_file", {"path": "/abs/校对稿.md"}),
                _tool_call("bash", {"command": "ls"}),
            ]
        ),
        _assistant(
            calls=[_tool_call("edit_file", {"file_path": "/abs/build.py"})]
        ),
    ]
    state = {"run_status": "failed", "last_error": "应用重启，运行中断"}
    block = rd.build_resume_digest("s1", state, messages=msgs)
    assert block is not None
    assert block.startswith("<resume-digest>")
    assert block.rstrip().endswith("</resume-digest>")
    assert "用户最近指令：校验第五章并生成文档" in block
    assert "未正常收尾（原因：应用重启，运行中断）" in block
    assert "已执行 2 步" in block
    assert "/abs/校对稿.md" in block
    assert "/abs/build.py" in block
    assert "read_file" in block


def test_build_resume_digest_modified_only_without_run_state():
    msgs = [
        _user("继续"),
        _assistant(calls=[_tool_call("write_file", {"path": "/abs/a.txt"})]),
    ]
    block = rd.build_resume_digest("s1", None, messages=msgs)
    assert block is not None
    assert "/abs/a.txt" in block
    assert "上次运行" not in block


def test_build_resume_digest_env_off(monkeypatch):
    monkeypatch.setenv("SAGE_RESUME_DIGEST", "0")
    msgs = [
        _user("x"),
        _assistant(calls=[_tool_call("write_file", {"path": "/a"})]),
    ]
    assert rd.build_resume_digest("s1", None, messages=msgs) is None


def test_build_resume_digest_write_paths_dedupe_and_limit():
    calls = [
        {"id": f"c{i}", "name": "write_file", "args": {"path": f"/f{i}.md"}}
        for i in range(8)
    ]
    calls.append({"id": "dup", "name": "write_file", "args": {"path": "/f5.md"}})
    msgs = [_user("继续"), _assistant(calls=calls)]
    block = rd.build_resume_digest("s1", None, messages=msgs)
    assert block is not None
    assert "/f0.md" not in block  # 只留最近 6 个
    assert "/f1.md" not in block
    for i in range(2, 8):
        assert f"/f{i}.md" in block


def test_build_resume_digest_respects_max_chars():
    msgs = [
        _user("目标" * 60),
        _assistant(
            calls=[
                _tool_call("write_file", {"path": "/very/long/path/" + "x" * 60})
                for _ in range(6)
            ]
        ),
    ]
    state = {"run_status": "failed", "last_error": "boom"}
    block = rd.build_resume_digest("s1", state, messages=msgs, max_chars=200)
    assert block is not None
    assert len(block) <= 200
    assert block.endswith("…</resume-digest>")
