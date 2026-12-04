"""plan_preflight M4 单测 —— 侦察缓存 + 工具事实提取（2026-12-04）。

从 ``test_plan_preflight.py`` 拆出：M4 新增的两条接线（缓存读写、工具事实
入账）单独成文件，避免主测试文件超出行数上限。
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from backend.orchestration import plan_preflight

pytestmark = pytest.mark.unit


async def _collect_emit(events: list):
    async def _emit(event) -> None:
        events.append(event)

    return _emit


# ---------------------------------------------------------------------------
# 侦察缓存
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_scout_cache_hit_skips_llm(monkeypatch):
    """M4: 缓存命中 → 不调 LLM，直接返回缓存事实并发 skip_reason 事件。"""
    cache = MagicMock()
    cache.get.return_value = {"facts": "1. 缓存事实"}
    monkeypatch.setattr(plan_preflight, "_build_scout_cache_service", lambda: cache)

    called = {"n": 0}

    async def fake_scout_agent(*args, **kwargs):
        called["n"] += 1
        return "不应被调用"

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_scout_agent)

    events: list = []
    result = await plan_preflight._scout(
        object(), "目标", await _collect_emit(events), [], session_id="s1"
    )

    assert result == "1. 缓存事实"
    assert called["n"] == 0
    assert cache.put.called is False
    assert any(e.get("skip_reason") == "scout_cache_hit" for e in events)


@pytest.mark.asyncio()
async def test_scout_cache_write_on_success(monkeypatch):
    """M4: 侦察成功 → 写入缓存（scope 为 session_id）。"""
    cache = MagicMock()
    cache.get.return_value = None
    monkeypatch.setattr(plan_preflight, "_build_scout_cache_service", lambda: cache)

    async def fake_scout_agent(*args, **kwargs):
        return "1. 新事实"

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_scout_agent)

    result = await plan_preflight._scout(
        object(), "目标", await _collect_emit([]), [], session_id="sess-9"
    )

    assert result == "1. 新事实"
    cache.put.assert_called_once()
    kwargs = cache.put.call_args.kwargs
    assert kwargs["scope"] == "sess-9"
    assert kwargs["payload"] == {"facts": "1. 新事实"}


@pytest.mark.asyncio()
async def test_scout_cache_disabled_no_cache_calls(monkeypatch):
    """M4: 缓存关闭（service 为 None）→ 不读不写缓存。"""
    monkeypatch.setattr(plan_preflight, "_build_scout_cache_service", lambda: None)

    async def fake_scout_agent(*args, **kwargs):
        return "1. 事实"

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_scout_agent)

    result = await plan_preflight._scout(
        object(), "目标", await _collect_emit([]), [], session_id="s1"
    )

    assert result == "1. 事实"


@pytest.mark.asyncio()
async def test_scout_cache_empty_result_not_written(monkeypatch):
    """M4: 侦察返回空 → 不写缓存（避免缓存空结果）。"""
    cache = MagicMock()
    cache.get.return_value = None
    monkeypatch.setattr(plan_preflight, "_build_scout_cache_service", lambda: cache)

    async def fake_scout_agent(*args, **kwargs):
        return ""

    monkeypatch.setattr(plan_preflight, "_run_scout_agent", fake_scout_agent)

    result = await plan_preflight._scout(
        object(), "目标", await _collect_emit([]), [], session_id="s1"
    )

    assert result == ""
    cache.put.assert_not_called()


# ---------------------------------------------------------------------------
# 工具事实提取
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_run_scout_agent_extracts_tool_facts(monkeypatch):
    """M4: 工具结果自动提取事实并入账（session_id 非空时）。"""
    from backend.core.legacy import agent as agent_module

    monkeypatch.setattr(
        "backend.tools.agent_tool._cleanup_subagent_workspace", lambda root: None
    )

    ingested: list = []
    monkeypatch.setattr(
        plan_preflight,
        "_ingest_tool_facts",
        lambda session_id, facts: ingested.append((session_id, facts)),
    )

    class _ToolCall:
        name = "web_search_google"

    class _ToolResult:
        content = json.dumps(
            {"url": "https://example.com", "title": "Example"}
        )

    class _Ev:
        def __init__(self, state, tool_call=None, tool_result=None, content=""):
            self.state = state
            self.tool_call = tool_call
            self.tool_result = tool_result
            self.content = content

    class FakeSubagent:
        def __init__(self, *args, **kwargs):
            self.tool_registry = None
            self.llm_client = None
            self._owned_workspace_root = None

        async def run_loop(self, messages, max_iterations=6, **kwargs):
            yield _Ev("acting", tool_call=_ToolCall())
            yield _Ev("observing", tool_result=_ToolResult())
            yield _Ev("done", content="事实清单")

    monkeypatch.setattr(agent_module, "SageAgent", FakeSubagent)

    answer = await plan_preflight._run_scout_agent(
        object(), "目标", session_id="sess-1"
    )

    assert answer == "事实清单"
    assert len(ingested) == 1
    session_id, facts = ingested[0]
    assert session_id == "sess-1"
    assert len(facts) == 1
    assert facts[0].subject == "https://example.com"
    assert facts[0].predicate == "search_result"


@pytest.mark.asyncio()
async def test_run_scout_agent_no_session_id_skips_ingest(monkeypatch):
    """M4: session_id 为空 → 不入账（无 scope 可用）。"""
    from backend.core.legacy import agent as agent_module

    monkeypatch.setattr(
        "backend.tools.agent_tool._cleanup_subagent_workspace", lambda root: None
    )

    ingested: list = []
    monkeypatch.setattr(
        plan_preflight,
        "_ingest_tool_facts",
        lambda session_id, facts: ingested.append((session_id, facts)),
    )

    class _Ev:
        state = "done"
        tool_call = None
        tool_result = None
        content = "事实清单"

    class FakeSubagent:
        def __init__(self, *args, **kwargs):
            self.tool_registry = None
            self.llm_client = None
            self._owned_workspace_root = None

        async def run_loop(self, messages, max_iterations=6, **kwargs):
            yield _Ev()

    monkeypatch.setattr(agent_module, "SageAgent", FakeSubagent)

    await plan_preflight._run_scout_agent(object(), "目标")

    assert len(ingested) == 1
    assert ingested[0][0] is None
    assert ingested[0][1] == []
