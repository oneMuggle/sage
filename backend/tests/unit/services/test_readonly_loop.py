# ruff: noqa: UP006, UP007, UP035, UP045
"""readonly_loop 测试：窄注册表 / 事件收口 / 失败回退 / 工作区反推。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from backend.chat.empty_response_guard import EMPTY_RESPONSE_FALLBACK_TEXT
from backend.services.readonly_loop import (
    build_evidence_registry,
    run_evidence_loop,
    workspace_from_sage_path,
)


def _event(state, content=None, error=None):
    return SimpleNamespace(
        state=SimpleNamespace(value=state), content=content, error=error
    )


class _FakeAgent:
    def __init__(self, events, delay=0.0):
        self.events = events
        self.delay = delay
        self.calls = []

    async def run_loop(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        for event in self.events:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield event


_MESSAGES = [
    {"role": "system", "content": "sys"},
    {"role": "user", "content": "user"},
]


def _run(agent, **kwargs):
    kwargs.setdefault("workspace_path", "/ws")
    kwargs.setdefault("max_iterations", 4)
    kwargs.setdefault("timeout", 5.0)
    kwargs.setdefault("agent_factory", lambda _registry: agent)
    return asyncio.run(run_evidence_loop(_MESSAGES, **kwargs))


def test_registry_is_narrow():
    names = set(build_evidence_registry("/ws").list_names())
    assert {"read_file", "list_dir"} <= names
    assert not any(name.startswith("browser_") for name in names)
    assert "http_download" not in names
    assert "memory_search" not in names


def test_done_returns_content_and_passes_iterations():
    agent = _FakeAgent([_event("done", content="  最终文本。  ")])
    content = _run(agent)
    assert content == "最终文本。"
    assert agent.calls[0][1]["max_iterations"] == 4


def test_failed_no_done_empty_and_placeholder_return_none():
    assert _run(_FakeAgent([_event("failed", error="boom")])) is None
    assert _run(_FakeAgent([_event("thinking")])) is None
    assert _run(_FakeAgent([_event("done", content="   ")])) is None
    assert (
        _run(_FakeAgent([_event("done", content=EMPTY_RESPONSE_FALLBACK_TEXT)]))
        is None
    )


def test_timeout_returns_none():
    agent = _FakeAgent([_event("done", content="慢")], delay=0.5)
    assert _run(agent, timeout=0.05) is None


def test_missing_workspace_returns_none_without_factory():
    called = {"factory": False}

    def factory(_registry):
        called["factory"] = True
        return _FakeAgent([])

    assert (
        asyncio.run(
            run_evidence_loop(
                _MESSAGES,
                workspace_path="",
                max_iterations=4,
                timeout=5.0,
                agent_factory=factory,
            )
        )
        is None
    )
    assert called["factory"] is False


def test_construction_exception_returns_none():
    def factory(_registry):
        raise RuntimeError("boom")

    assert (
        asyncio.run(
            run_evidence_loop(
                _MESSAGES,
                workspace_path="/ws",
                max_iterations=4,
                timeout=5.0,
                agent_factory=factory,
            )
        )
        is None
    )


def test_workspace_from_sage_path(tmp_path):
    run_dir = tmp_path / "ws" / ".sage" / "literature_runs" / "run-1"
    run_dir.mkdir(parents=True)
    assert workspace_from_sage_path(run_dir) == str((tmp_path / "ws").resolve())
    assert workspace_from_sage_path(tmp_path / "nowhere") is None
