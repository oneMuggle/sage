# ruff: noqa: UP006, UP007, UP035, UP045
"""agentic writer 测试：事件收口 / 失败与超时回退 / 注册表 / 提示词。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from backend.research_writing import agent_writer
from backend.research_writing.agent_writer import write_section_with_tools


def _brief():
    return SimpleNamespace(
        research_question="检索增强如何降低幻觉？",
        hypotheses=(),
        key_concepts=(),
        method_hints=(),
    )


def _paper(key, title, abstract):
    return SimpleNamespace(
        paper_key=key, title=title, year="2024", venue="ACL", abstract=abstract
    )


def _plan(keys=("p1",)):
    return SimpleNamespace(
        id="s1",
        title="相关工作",
        summary="检索增强综述",
        source_keys=tuple(keys),
        order=0,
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


def _run(agent, **kwargs):
    captured = {}

    def factory(registry):
        captured["registry"] = registry
        return agent

    kwargs.setdefault("workspace_path", "/ws")
    kwargs.setdefault("agent_factory", factory)
    draft = asyncio.run(
        write_section_with_tools(
            _brief(),
            _plan(),
            papers=[_paper("p1", "RAG", "检索增强生成。")],
            **kwargs,
        )
    )
    return draft, captured


def test_done_event_returns_verified_draft():
    agent = _FakeAgent(
        [_event("thinking"), _event("done", content="  正文 [cite:p1]。  ")]
    )
    draft, captured = _run(agent)
    assert draft is not None
    assert draft.content == "正文 [cite:p1]。"
    assert draft.verification["ok"] is True
    messages, kwargs = agent.calls[0]
    assert kwargs["max_iterations"] == 6
    assert "工具使用" in messages[1]["content"]
    names = set(captured["registry"].list_names())
    assert {"read_file", "list_dir"} <= names
    # 写作路径的窄工具集：不得暴露浏览器写操作 / 下载工具
    assert not any(name.startswith("browser_") for name in names)
    assert "http_download" not in names
    assert "memory_search" not in names


def test_empty_response_fallback_text_returns_none():
    from backend.chat.empty_response_guard import EMPTY_RESPONSE_FALLBACK_TEXT

    draft, _captured = _run(
        _FakeAgent([_event("done", content=EMPTY_RESPONSE_FALLBACK_TEXT)])
    )
    assert draft is None


def test_agent_factory_exception_returns_none():
    def factory(_registry):
        raise RuntimeError("boom")

    draft = asyncio.run(
        write_section_with_tools(
            _brief(), _plan(), workspace_path="/ws", agent_factory=factory
        )
    )
    assert draft is None


def test_failed_event_returns_none():
    draft, _captured = _run(_FakeAgent([_event("failed", error="boom")]))
    assert draft is None


def test_no_done_event_returns_none():
    draft, _captured = _run(_FakeAgent([_event("thinking")]))
    assert draft is None


def test_empty_answer_returns_none():
    draft, _captured = _run(_FakeAgent([_event("done", content="   ")]))
    assert draft is None


def test_timeout_returns_none():
    agent = _FakeAgent([_event("done", content="慢正文。")], delay=0.5)
    draft, _captured = _run(agent, timeout_override=0.05)
    assert draft is None


def test_missing_workspace_returns_none():
    called = {"factory": False}

    def factory(_registry):
        called["factory"] = True
        return _FakeAgent([])

    draft = asyncio.run(
        write_section_with_tools(
            _brief(), _plan(), workspace_path="", agent_factory=factory
        )
    )
    assert draft is None
    assert called["factory"] is False


def test_env_parsing(monkeypatch):
    monkeypatch.setenv("SAGE_AGENTIC_WRITING", "1")
    monkeypatch.setenv("SAGE_AGENTIC_WRITING_MAX_ITERATIONS", "4")
    monkeypatch.setenv("SAGE_AGENTIC_WRITING_TIMEOUT", "30")
    assert agent_writer.agentic_enabled() is True
    assert agent_writer.max_iterations() == 4
    assert agent_writer.timeout_seconds() == 30.0


def test_env_defaults_and_invalid_values(monkeypatch):
    monkeypatch.delenv("SAGE_AGENTIC_WRITING", raising=False)
    monkeypatch.setenv("SAGE_AGENTIC_WRITING_MAX_ITERATIONS", "abc")
    monkeypatch.setenv("SAGE_AGENTIC_WRITING_TIMEOUT", "x")
    assert agent_writer.agentic_enabled() is False
    assert agent_writer.max_iterations() == agent_writer.DEFAULT_MAX_ITERATIONS
    assert agent_writer.timeout_seconds() == agent_writer.DEFAULT_TIMEOUT_S
