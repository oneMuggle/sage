"""P5-T2：session_read 工具 + 子代理预算/权限细化测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.domain.network_policy import NetworkMode, NetworkPolicy
from backend.tools import session_read_tool as session_read_module
from backend.tools.session_read_tool import (
    SUBAGENT_SESSION_READ_MAX_CALLS,
    SUBAGENT_SESSION_READ_MAX_CHARS,
    SUBAGENT_SESSION_READ_MAX_LIMIT,
    SessionReadTool,
    build_subagent_session_read_tool,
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


def _patch_long_contents(monkeypatch, contents):
    def fake_get_by_session(self, session_id, limit=100, offset=0):
        return _fake_messages(contents[:limit])

    monkeypatch.setattr(
        "backend.data.session_repo.MessageRepository.get_by_session",
        fake_get_by_session,
    )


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


def test_subagent_variant_clamps_limit_to_30(fake_repo):
    tool = build_subagent_session_read_tool()

    assert tool.execute(session_id="s-old", limit=100).content["limit"] == 30
    assert tool.execute(session_id="s-old", limit=5).content["limit"] == 5
    assert SUBAGENT_SESSION_READ_MAX_LIMIT == 30


def test_subagent_budget_exhausted_after_three_calls(fake_repo):
    tool = build_subagent_session_read_tool()
    assert SUBAGENT_SESSION_READ_MAX_CALLS == 3

    for _ in range(3):
        assert tool.execute(session_id="s-old").success is True
    blocked = tool.execute(session_id="s-old")

    assert blocked.success is False
    assert blocked.error_info["code"] == "session_read_budget_exhausted"
    assert str(SUBAGENT_SESSION_READ_MAX_CALLS) in (blocked.error or "")


def test_subagent_char_budget_truncates_and_omits(monkeypatch):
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
    monkeypatch.setattr(
        session_read_module,
        "current_tool_context",
        lambda: SimpleNamespace(session_id="s-parent"),
    )
    tool = build_subagent_session_read_tool()

    blocked = tool.execute(session_id="s-parent")
    assert blocked.success is False
    assert blocked.error_info["code"] == "session_read_current_session_forbidden"

    allowed = tool.execute(session_id="s-old")
    assert allowed.success is True


def test_main_tool_allows_current_session(fake_repo, monkeypatch):
    monkeypatch.setattr(
        session_read_module,
        "current_tool_context",
        lambda: SimpleNamespace(session_id="s-parent"),
    )
    tool = SessionReadTool()

    assert tool.execute(session_id="s-parent").success is True


def test_budget_counts_only_executed_calls(fake_repo, monkeypatch):
    monkeypatch.setattr(
        session_read_module,
        "current_tool_context",
        lambda: SimpleNamespace(session_id="s-parent"),
    )
    tool = build_subagent_session_read_tool()

    # 校验期失败（空 id / 禁止当前会话）不消耗预算
    assert tool.execute(session_id="").success is False
    assert tool.execute(session_id="s-parent").success is False
    for _ in range(3):
        assert tool.execute(session_id="s-old").success is True
    assert tool.execute(session_id="s-old").error_info["code"] == (
        "session_read_budget_exhausted"
    )


def test_readonly_registry_has_subagent_session_tools():
    from backend.tools.agent_tool import build_readonly_tool_registry

    registry = build_readonly_tool_registry(
        network_policy=NetworkPolicy(mode=NetworkMode.OFFLINE)
    )
    names = set(registry.list_names())

    assert {"session_search", "session_read", "lsp"} <= names
    read_tool = registry.get("session_read")
    assert read_tool is not None
    assert read_tool._max_calls == SUBAGENT_SESSION_READ_MAX_CALLS
