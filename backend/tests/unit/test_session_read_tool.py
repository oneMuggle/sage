"""P5-T2：session_read/session_search 子代理预算/权限细化测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.domain.network_policy import NetworkMode, NetworkPolicy
from backend.tools import (
    session_read_tool as session_read_module,
    session_search_tool as session_search_module,
)
from backend.tools.session_read_tool import (
    SUBAGENT_SESSION_READ_MAX_CALLS,
    SUBAGENT_SESSION_READ_MAX_CHARS,
    SUBAGENT_SESSION_READ_MAX_LIMIT,
    SessionReadTool,
    build_subagent_session_read_tool,
)
from backend.tools.session_search_tool import (
    SUBAGENT_SESSION_SEARCH_MAX_CALLS,
    SessionSearchTool,
    build_subagent_session_search_tool,
)

pytestmark = pytest.mark.unit


def _fake_messages(contents):
    return [
        SimpleNamespace(
            id=f"m{i}",
            session_id="s-old",
            role="user",
            content=content,
            created_at=1000 + i,
        )
        for i, content in enumerate(contents)
    ]


@pytest.fixture()
def fake_repo(monkeypatch):
    calls = []

    def fake_get_by_session(self, session_id, limit=100, offset=0):
        calls.append({"session_id": session_id, "limit": limit, "offset": offset})
        return _fake_messages(["hello"])

    monkeypatch.setattr(
        "backend.data.session_repo.MessageRepository.get_by_session",
        fake_get_by_session,
    )
    return calls


def _as_subagent_context(monkeypatch, session_id="s-parent"):
    """模拟子代理线程里可见的当前（父）会话上下文。"""
    ctx = SimpleNamespace(session_id=session_id)
    monkeypatch.setattr(session_read_module, "current_tool_context", lambda: ctx)
    monkeypatch.setattr(session_search_module, "current_tool_context", lambda: ctx)


def _patch_long_contents(monkeypatch, contents):
    def fake_get_by_session(self, session_id, limit=100, offset=0):
        return _fake_messages(contents[:limit])

    monkeypatch.setattr(
        "backend.data.session_repo.MessageRepository.get_by_session",
        fake_get_by_session,
    )


class _FakeIndex:
    def __init__(self, hits):
        self.hits = hits
        self.calls = []

    def search(self, query, session_id=None, limit=10):
        self.calls.append({"query": query, "session_id": session_id, "limit": limit})
        return list(self.hits)


def test_default_tool_behavior_unchanged(fake_repo):
    tool = SessionReadTool()
    result = tool.execute(session_id="s-old", limit=5)

    assert result.success is True
    assert set(result.content) == {
        "session_id",
        "offset",
        "limit",
        "messages",
        "total_returned",
    }
    assert result.content["limit"] == 5
    # 主 agent 上限仍是 100
    assert tool.execute(session_id="s-old", limit=1000).content["limit"] == 100
    assert fake_repo[-1]["session_id"] == "s-old"


def test_subagent_variant_clamps_limit_to_30(fake_repo, monkeypatch):
    _as_subagent_context(monkeypatch)
    tool = build_subagent_session_read_tool()

    assert tool.execute(session_id="s-old", limit=100).content["limit"] == 30
    assert tool.execute(session_id="s-old", limit=5).content["limit"] == 5
    assert SUBAGENT_SESSION_READ_MAX_LIMIT == 30


def test_subagent_budget_exhausted_after_three_calls(fake_repo, monkeypatch):
    _as_subagent_context(monkeypatch)
    tool = build_subagent_session_read_tool()
    assert SUBAGENT_SESSION_READ_MAX_CALLS == 3

    for _ in range(3):
        assert tool.execute(session_id="s-old").success is True
    blocked = tool.execute(session_id="s-old")

    assert blocked.success is False
    assert blocked.error_info["code"] == "session_read_budget_exhausted"
    assert str(SUBAGENT_SESSION_READ_MAX_CALLS) in (blocked.error or "")


def test_subagent_char_budget_truncates_and_omits(monkeypatch):
    _as_subagent_context(monkeypatch)
    _patch_long_contents(monkeypatch, ["a" * 8000, "b" * 9000, "c" * 1000])
    tool = build_subagent_session_read_tool()
    assert SUBAGENT_SESSION_READ_MAX_CHARS == 16_000

    result = tool.execute(session_id="s-old", limit=3)

    assert result.success is True
    content = result.content
    assert content["truncated"] is True
    assert content["omitted"] == 1
    assert content["hint"]
    messages = content["messages"]
    assert len(messages) == 2
    assert messages[0]["content"] == "a" * 8000
    assert messages[1]["truncated"] is True
    assert messages[1]["content"].startswith("b" * 100)
    assert messages[1]["content"].endswith("…[已截断]")
    assert len(messages[1]["content"]) == 8000 + len("…[已截断]")


def test_subagent_forbids_current_session(fake_repo, monkeypatch):
    _as_subagent_context(monkeypatch)
    tool = build_subagent_session_read_tool()

    blocked = tool.execute(session_id="s-parent")
    assert blocked.success is False
    assert blocked.error_info["code"] == "session_read_current_session_forbidden"

    allowed = tool.execute(session_id="s-old")
    assert allowed.success is True


def test_subagent_fails_closed_without_context(fake_repo, monkeypatch):
    """review H2：上下文缺失（同步通路不复制 contextvars）时 fail-closed。"""
    monkeypatch.setattr(session_read_module, "current_tool_context", lambda: None)
    tool = build_subagent_session_read_tool()

    result = tool.execute(session_id="s-old")

    assert result.success is False
    assert result.error_info["code"] == "session_read_context_missing"


def test_main_tool_allows_current_session(fake_repo, monkeypatch):
    _as_subagent_context(monkeypatch)
    tool = SessionReadTool()

    assert tool.execute(session_id="s-parent").success is True


def test_budget_counts_only_executed_calls(fake_repo, monkeypatch):
    _as_subagent_context(monkeypatch)
    tool = build_subagent_session_read_tool()

    # 校验期失败（空 id / 禁止当前会话）不消耗预算
    assert tool.execute(session_id="").success is False
    assert tool.execute(session_id="s-parent").success is False
    for _ in range(3):
        assert tool.execute(session_id="s-old").success is True
    assert tool.execute(session_id="s-old").error_info["code"] == (
        "session_read_budget_exhausted"
    )


def test_subagent_session_search_forbids_current_session_param(monkeypatch):
    _as_subagent_context(monkeypatch)
    index = _FakeIndex([])
    tool = SessionSearchTool(index=index, forbid_current_session=True)

    result = tool.execute(query="x", session_id="s-parent", include_summaries=False)

    assert result.success is False
    assert result.error_info["code"] == "session_search_current_session_forbidden"
    assert index.calls == []


def test_subagent_session_search_filters_current_session_hits(monkeypatch):
    _as_subagent_context(monkeypatch)
    index = _FakeIndex(
        [
            {
                "message_id": "m1",
                "session_id": "s-parent",
                "role": "user",
                "excerpt": "parent text",
            },
            {
                "message_id": "m2",
                "session_id": "s-old",
                "role": "user",
                "excerpt": "old text",
            },
        ]
    )
    tool = SessionSearchTool(index=index, forbid_current_session=True)

    result = tool.execute(query="x", include_summaries=False)

    assert result.success is True
    assert [m["session_id"] for m in result.content["matches"]] == ["s-old"]
    assert result.content["filtered_current_session"] == 1


def test_subagent_session_search_budget(monkeypatch):
    _as_subagent_context(monkeypatch)
    tool = build_subagent_session_search_tool()
    tool.index = _FakeIndex([])
    assert SUBAGENT_SESSION_SEARCH_MAX_CALLS == 3

    for _ in range(3):
        assert tool.execute(query="x", include_summaries=False).success is True
    blocked = tool.execute(query="x", include_summaries=False)

    assert blocked.success is False
    assert blocked.error_info["code"] == "session_search_budget_exhausted"


def test_subagent_session_search_fails_closed_without_context(monkeypatch):
    monkeypatch.setattr(session_read_module, "current_tool_context", lambda: None)
    monkeypatch.setattr(session_search_module, "current_tool_context", lambda: None)
    tool = build_subagent_session_search_tool()
    tool.index = _FakeIndex([])

    result = tool.execute(query="x", include_summaries=False)

    assert result.success is False
    assert result.error_info["code"] == "session_search_context_missing"


def test_readonly_registry_has_subagent_session_tools(fake_repo, monkeypatch):
    """只读注册表暴露 lsp/session 历史工具；session_read 为预算版（行为断言）。"""
    from backend.tools.agent_tool import build_readonly_tool_registry

    _as_subagent_context(monkeypatch)
    registry = build_readonly_tool_registry(
        network_policy=NetworkPolicy(mode=NetworkMode.OFFLINE)
    )
    names = set(registry.list_names())

    assert {"session_search", "session_read", "lsp"} <= names
    read_tool = registry.get("session_read")
    assert read_tool is not None
    for _ in range(SUBAGENT_SESSION_READ_MAX_CALLS):
        assert read_tool.execute(session_id="s-old").success is True
    blocked = read_tool.execute(session_id="s-old")
    assert blocked.error_info["code"] == "session_read_budget_exhausted"
