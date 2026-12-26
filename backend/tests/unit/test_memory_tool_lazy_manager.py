# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""M11 回归：记忆工具惰性回退全局 MemoryManager（scout/agent 子代理未初始化修复）。"""

from __future__ import annotations

import pytest

from backend.domain.tool_policy import ToolPolicy
from backend.tools.context import (
    ToolExecutionContext,
    reset_tool_context,
    set_tool_context,
)
from backend.tools.memory_tool import MemorySearchTool

pytestmark = pytest.mark.unit


def _ctx():
    return ToolExecutionContext(
        session_id="s-mem",
        stream_id="st-mem",
        binding_generation=1,
        office_doc_scope=frozenset(),
        agent_id="primary",
    )


class _FakeManager:
    def __init__(self) -> None:
        self.calls = []

    def search_memories(self, query, memory_type, limit, **kwargs):
        self.calls.append((query, memory_type, limit, kwargs))
        return [{"session_id": "s-mem", "content": "记住的事实"}]


def test_search_tool_lazily_resolves_global_manager(monkeypatch):
    """未注入 manager（registry 换装丢掉 inject）→ 首次调用惰性取全局单例。"""
    fake = _FakeManager()
    import backend.memory.registry as mem_registry

    monkeypatch.setattr(mem_registry, "get_memory_manager", lambda: fake)

    tool = MemorySearchTool(policy=ToolPolicy())
    assert tool.memory is None
    token = set_tool_context(_ctx())
    try:
        result = tool.execute(query="事实")
    finally:
        reset_tool_context(token)

    assert result.success is True
    assert result.content["results"][0]["content"] == "记住的事实"
    assert tool.memory is fake  # 解析后缓存回实例
    assert fake.calls
    assert fake.calls[0][0] == "事实"


def test_search_tool_keeps_error_when_manager_unavailable(monkeypatch):
    import backend.memory.registry as mem_registry

    def _boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(mem_registry, "get_memory_manager", _boom)

    tool = MemorySearchTool(policy=ToolPolicy())
    token = set_tool_context(_ctx())
    try:
        result = tool.execute(query="x")
    finally:
        reset_tool_context(token)
    assert result.success is False
    assert "记忆管理器未初始化" in (result.error or "")


def test_injected_manager_is_not_overwritten(monkeypatch):
    injected = _FakeManager()
    import backend.memory.registry as mem_registry

    def _should_not_call():
        raise AssertionError("已注入 manager 时不应回退全局单例")

    monkeypatch.setattr(mem_registry, "get_memory_manager", _should_not_call)
    tool = MemorySearchTool(memory=injected, policy=ToolPolicy())
    token = set_tool_context(_ctx())
    try:
        result = tool.execute(query="q")
    finally:
        reset_tool_context(token)
    assert result.success is True
    assert tool.memory is injected
