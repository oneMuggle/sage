"""P2-R：AgentTool 全局子代理容量/单 run 总数上限集成测试。"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from backend.orchestration.subagent_capacity import (
    get_subagent_governor,
    reset_subagent_governor,
)
from backend.tools.agent_tool import AgentTool
from backend.tools.context import (
    ToolExecutionContext,
    reset_tool_context,
    set_tool_context,
)

pytestmark = pytest.mark.unit


def _ctx(stream_id: str = "stream-cap", session_id: str = "sess-cap"):
    return ToolExecutionContext(
        session_id=session_id,
        stream_id=stream_id,
        binding_generation=1,
        office_doc_scope=frozenset(),
    )


@pytest.mark.asyncio()
async def test_agent_tool_rejects_when_run_total_limit_reached(monkeypatch):
    monkeypatch.setenv("SAGE_MAX_TOTAL_SUBAGENTS_PER_RUN", "1")
    gov = get_subagent_governor()
    assert gov.try_reserve_total("stream-cap", limit=1)[0] is True

    called = []
    tool = AgentTool(llm_client=MagicMock())

    async def _fake(*args, **kwargs):
        called.append(1)
        return ("ok", None)

    monkeypatch.setattr(tool, "_run_subagent_async", _fake)
    token = set_tool_context(_ctx())
    try:
        res = await tool.execute_async(description="d", prompt="p")
    finally:
        reset_tool_context(token)

    assert res.success is False
    assert "subagent_limit_per_run" in (res.error or "")
    assert called == []


@pytest.mark.asyncio()
async def test_agent_tool_holds_global_seat_during_execution(monkeypatch):
    monkeypatch.setenv("SAGE_MAX_TOTAL_SUBAGENTS_PER_RUN", "5")
    tool = AgentTool(llm_client=MagicMock())
    observed = {}

    async def _fake(*args, **kwargs):
        observed["in_use"] = get_subagent_governor().snapshot()["in_use"]
        return ("answer", None)

    monkeypatch.setattr(tool, "_run_subagent_async", _fake)
    token = set_tool_context(_ctx(stream_id="stream-seat"))
    try:
        res = await tool.execute_async(description="d", prompt="p")
    finally:
        reset_tool_context(token)

    assert res.success is True
    assert observed["in_use"] == 1
    snap = get_subagent_governor().snapshot()
    assert snap["in_use"] == 0
    assert snap["run_totals"]["stream-seat"] == 1


@pytest.mark.asyncio()
async def test_agent_tool_global_concurrency_across_calls(monkeypatch):
    monkeypatch.setenv("SAGE_GLOBAL_MAX_CONCURRENT_SUBAGENTS", "1")
    monkeypatch.setenv("SAGE_MAX_TOTAL_SUBAGENTS_PER_RUN", "10")
    reset_subagent_governor()
    tool = AgentTool(llm_client=MagicMock())
    gate = asyncio.Event()
    active = 0
    max_active = 0

    async def _fake(*args, **kwargs):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            await gate.wait()
            return ("answer", None)
        finally:
            active -= 1

    monkeypatch.setattr(tool, "_run_subagent_async", _fake)

    async def _call(stream_id: str):
        token = set_tool_context(_ctx(stream_id=stream_id))
        try:
            return await tool.execute_async(description="d", prompt="p")
        finally:
            reset_tool_context(token)

    t1 = asyncio.create_task(_call("stream-a"))
    t2 = asyncio.create_task(_call("stream-b"))
    for _ in range(200):
        if get_subagent_governor().snapshot()["in_use"] == 1:
            break
        await asyncio.sleep(0.005)
    await asyncio.sleep(0.02)
    snap = get_subagent_governor().snapshot()
    assert snap["in_use"] == 1
    assert snap["waiting"] == 1
    assert max_active == 1

    gate.set()
    r1, r2 = await asyncio.gather(t1, t2)
    assert r1.success is True
    assert r2.success is True
    assert max_active == 1
    snap2 = get_subagent_governor().snapshot()
    assert snap2["in_use"] == 0
    assert snap2["waiting"] == 0
