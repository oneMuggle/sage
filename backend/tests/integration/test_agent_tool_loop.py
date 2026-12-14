"""
M5 — integration: primary agent loop spawns a sub-agent via the `agent` tool.

run_loop with a mocked primary LLM issuing an ``agent`` tool call:
- a lane appears in the LaneRegistry (source=subagent) and ends SUCCEEDED
- the tool result fed back into the loop carries the sub-agent's answer
- the primary loop reaches DONE (both LLM clients mocked, distinguished via
  side_effect queues)
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.core.legacy.agent import SageAgent
from backend.core.legacy.agent_state import AgentState
from backend.core.legacy.llm_client import LLMResponse, LLMToolCall
from backend.domain.risk import RiskClass
from backend.orchestration.lane_registry import LaneRegistry
from backend.orchestration.models import LaneStatus
from backend.tools.agent_tool import AgentTool
from backend.tools.base import BaseTool, ToolResult, ToolSchema
from backend.tools.bash_validation import validate_bash
from backend.tools.permissions import (
    PermissionEnforcer,
    PermissionMode,
    PermissionRule,
)


def _allow_agent_enforcer() -> PermissionEnforcer:
    """agent 工具是 EXECUTE 能力（见 TOOL_CAPABILITIES），workspace_write 下
    默认需要逐次审批。本文件的用例验证的是子代理循环机制而非权限矩阵，
    故显式放行——权限行为本身由
    TestAgentToolPermissions.test_agent_tool_needs_approval_without_rule
    与 test_permissions_enforcer.py 覆盖。
    """
    return PermissionEnforcer(
        mode=PermissionMode.WORKSPACE_WRITE,
        rules=[PermissionRule(tool_pattern="agent", decision="allow")],
        bash_validator=validate_bash,
    )


def _primary_first_turn() -> LLMResponse:
    """Primary LLM decides to delegate via the agent tool."""
    return LLMResponse(
        content="",
        finish_reason="tool_calls",
        tool_calls=[
            LLMToolCall(
                id="call_primary_1",
                name="agent",
                arguments=json.dumps(
                    {
                        "description": "Compute the answer",
                        "prompt": "Figure out 6*7 and report the number.",
                    }
                ),
            )
        ],
    )


def _primary_final_turn() -> LLMResponse:
    """Primary LLM wraps up with the final answer."""
    return LLMResponse(content="The sub-agent computed 42.", finish_reason="stop")


def _sub_done_turn() -> LLMResponse:
    return LLMResponse(content="sub answer: 42", finish_reason="stop")


class TestAgentToolInRunLoop:
    @pytest.mark.asyncio()
    async def test_run_loop_spawns_subagent_lane_and_reaches_done(self):
        # Arrange — primary agent with mocked LLM (side_effect queue).
        agent = SageAgent()
        agent.permission_enforcer = _allow_agent_enforcer()  # no llm_config; injected below
        agent.permission_enforcer = _allow_agent_enforcer()
        primary_llm = MagicMock()
        primary_llm.chat = AsyncMock(
            side_effect=[_primary_first_turn(), _primary_final_turn()]
        )
        agent.llm_client = primary_llm

        # Register the agent tool with its OWN mocked sub LLM client.
        sub_llm = MagicMock()
        sub_llm.chat = AsyncMock(side_effect=[_sub_done_turn()])
        agent.tool_registry.register(AgentTool(llm_client=sub_llm))

        messages = [
            {"role": "system", "content": "You are Sage."},
            {"role": "user", "content": "What is 6*7? Delegate if needed."},
        ]

        # Act — drive the loop.
        events = [event async for event in agent.run_loop(messages, max_iterations=5)]

        # Assert — loop reached DONE with the final answer.
        terminal = [e for e in events if e.state == AgentState.DONE]
        assert len(terminal) == 1
        assert terminal[0].content == "The sub-agent computed 42."

        # The agent tool executed (ACTING + OBSERVING pair).
        acting = [
            e
            for e in events
            if e.state == AgentState.ACTING and e.tool_call and e.tool_call.name == "agent"
        ]
        observing = [
            e
            for e in events
            if e.state == AgentState.OBSERVING and e.tool_call and e.tool_call.name == "agent"
        ]
        assert len(acting) == 1
        assert len(observing) == 1

        # Tool result carries the sub-agent's answer + lane id.
        tool_result = observing[0].tool_result
        assert tool_result is not None
        assert tool_result.is_error is False
        payload = json.loads(tool_result.content)
        assert payload["answer"].startswith('<subagent_result trust="untrusted_data">')
        assert "sub answer: 42" in payload["answer"]
        assert payload["stop_reason"] == "done"
        lane_id = payload["lane_id"]

        # Lane appeared in the real LaneRegistry and succeeded.
        lane = LaneRegistry().get_lane(lane_id)
        assert lane is not None
        assert lane.status == LaneStatus.SUCCEEDED
        assert lane.metadata.get("source") == "subagent"
        assert lane.agent_id == "subagent"

        # Both LLMs used exactly their queued turns.
        assert primary_llm.chat.await_count == 2
        assert sub_llm.chat.await_count == 1

        # The sub-answer was fed back into the primary conversation.
        tool_messages = [m for m in messages if m["role"] == "tool"]
        assert len(tool_messages) == 1
        assert "sub answer: 42" in tool_messages[0]["content"]

    @pytest.mark.asyncio()
    async def test_run_loop_survives_subagent_failure(self):
        """Sub-agent LLM failure → error tool result, primary loop continues."""
        agent = SageAgent()
        agent.permission_enforcer = _allow_agent_enforcer()
        primary_llm = MagicMock()
        primary_llm.chat = AsyncMock(
            side_effect=[_primary_first_turn(), _primary_final_turn()]
        )
        agent.llm_client = primary_llm

        failing_sub_llm = MagicMock()
        failing_sub_llm.chat = AsyncMock(side_effect=RuntimeError("sub llm down"))
        agent.tool_registry.register(AgentTool(llm_client=failing_sub_llm))

        messages = [
            {"role": "system", "content": "You are Sage."},
            {"role": "user", "content": "delegate something"},
        ]

        events = [event async for event in agent.run_loop(messages, max_iterations=5)]

        # Loop still DONEs — primary LLM saw the error and continued.
        assert any(e.state == AgentState.DONE for e in events)
        observing = [e for e in events if e.state == AgentState.OBSERVING]
        assert observing[0].tool_result.is_error is True
        assert "subagent_failed" in observing[0].tool_result.content

        # Failed lane recorded for board visibility.
        lanes = LaneRegistry().list_all_lanes()
        assert len(lanes) == 1
        assert lanes[0].status == LaneStatus.FAILED


class TestAgentToolLoopSafety:
    @pytest.mark.asyncio()
    async def test_subagent_timeout_fails_lane_and_loop_continues(self, monkeypatch):
        """HIGH: hung sub-run → 超时 tool error, lane FAILED, loop → DONE."""
        monkeypatch.setattr("backend.tools.agent_tool.SUBAGENT_TIMEOUT_S", 0.2)

        agent = SageAgent()
        agent.permission_enforcer = _allow_agent_enforcer()
        primary_llm = MagicMock()
        primary_llm.chat = AsyncMock(
            side_effect=[_primary_first_turn(), _primary_final_turn()]
        )
        agent.llm_client = primary_llm

        tool = AgentTool(llm_client=MagicMock())

        async def _hang(llm_client, description, prompt, event_sink=None):
            # live-events P2: execute_async 走事件循环协程,签名带 event_sink;
            # wait_for 超时会真正取消本协程（根修 L12 遗弃线程）。
            await asyncio.sleep(1.0)
            return "too late", None

        monkeypatch.setattr(tool, "_run_subagent_async", _hang)
        agent.tool_registry.register(tool)

        messages = [
            {"role": "system", "content": "You are Sage."},
            {"role": "user", "content": "delegate and wait"},
        ]

        events = [event async for event in agent.run_loop(messages, max_iterations=5)]

        # Error tool result fed back to the primary LLM…
        observing = [e for e in events if e.state == AgentState.OBSERVING]
        assert len(observing) == 1
        assert observing[0].tool_result.is_error is True
        assert "超时" in observing[0].tool_result.content
        assert "timeout" in observing[0].tool_result.content
        # …and the loop still reached DONE.
        assert any(e.state == AgentState.DONE for e in events)
        # Lane ended FAILED with the timeout reason.
        lanes = LaneRegistry().list_all_lanes()
        assert len(lanes) == 1
        assert lanes[0].status == LaneStatus.FAILED
        assert "timeout" in (lanes[0].error or "")

    @pytest.mark.asyncio()
    async def test_agent_tool_offloaded_event_loop_stays_responsive(self, monkeypatch):
        """HIGH: the agent tool sub-run is cooperative async on the event loop
        (live-events P2) — a concurrent ticker keeps advancing while the slow
        sub-run is awaited. (The old thread-offload contract is replaced:
        timeouts now cancel the sub-run instead of abandoning a thread.)"""
        agent = SageAgent()
        agent.permission_enforcer = _allow_agent_enforcer()
        primary_llm = MagicMock()
        primary_llm.chat = AsyncMock(
            side_effect=[_primary_first_turn(), _primary_final_turn()]
        )
        agent.llm_client = primary_llm

        sub_llm = MagicMock()
        sub_llm.chat = AsyncMock(side_effect=[_sub_done_turn()])
        tool = AgentTool(llm_client=sub_llm)

        async def _slow_run(llm_client, description, prompt, event_sink=None):
            await asyncio.sleep(0.5)
            return "sub answer: 42", None

        monkeypatch.setattr(tool, "_run_subagent_async", _slow_run)
        agent.tool_registry.register(tool)

        messages = [
            {"role": "system", "content": "You are Sage."},
            {"role": "user", "content": "delegate something"},
        ]

        ticks = {"count": 0}

        async def _ticker():
            while True:
                await asyncio.sleep(0.05)
                ticks["count"] += 1

        async def _drive():
            return [event async for event in agent.run_loop(messages, max_iterations=5)]

        ticker_task = asyncio.ensure_future(_ticker())
        try:
            events = await _drive()
        finally:
            ticker_task.cancel()

        # Loop reached DONE with the sub-answer wired in.
        assert any(e.state == AgentState.DONE for e in events)
        # The 0.5s sub-run offered ~10 tick slots; ≥3 proves the loop thread
        # was NOT blocked inside the agent tool call (a blocking dispatch
        # would starve the ticker for the whole window → ~0 ticks).
        assert ticks["count"] >= 3


class TestAgentToolPermissions:
    """agent 工具的能力分类是安全边界，在 run_loop 层面回归。"""

    @pytest.mark.asyncio()
    async def test_agent_tool_needs_approval_without_rule(self):
        """无 allow 规则时，workspace_write 下派生子代理必须被闸口拦截。

        agent 归 EXECUTE（TOOL_CAPABILITIES）。测试环境无审批闸口 →
        default-deny，注入错误 ToolResult 且循环继续（不抛异常）。
        若有人把它降为 READ/WRITE，本用例会失败。
        """
        # Arrange —— 刻意不注入 _allow_agent_enforcer()，用默认执行器
        agent = SageAgent()
        primary_llm = MagicMock()
        primary_llm.chat = AsyncMock(
            side_effect=[_primary_first_turn(), _primary_final_turn()]
        )
        agent.llm_client = primary_llm

        sub_llm = MagicMock()
        sub_llm.chat = AsyncMock(side_effect=[_sub_done_turn()])
        agent.tool_registry.register(AgentTool(llm_client=sub_llm))

        messages = [
            {"role": "system", "content": "You are Sage."},
            {"role": "user", "content": "What is 6*7? Delegate if needed."},
        ]

        # Act
        events = [event async for event in agent.run_loop(messages, max_iterations=5)]

        # Assert —— 工具调用被拒，但循环优雅走到 DONE
        observing = [
            e
            for e in events
            if e.state == AgentState.OBSERVING
            and e.tool_call
            and e.tool_call.name == "agent"
        ]
        assert len(observing) == 1
        tool_result = observing[0].tool_result
        assert tool_result is not None
        assert tool_result.is_error is True
        assert "权限拒绝" in tool_result.content
        assert any(e.state == AgentState.DONE for e in events)

        # 子代理从未真正启动
        sub_llm.chat.assert_not_awaited()


# ---------------------------------------------------------------------------
# 阻塞型工具卸载（2026-09-04 T1：bash/repl 不得阻塞事件循环）
# ---------------------------------------------------------------------------


class _SlowBlockingTool(BaseTool):
    """is_blocking=True 的假工具：execute() 内同步 sleep，模拟长命令。"""

    risk = RiskClass.READ  # 无副作用 → 免走审批矩阵，聚焦分发机制本身
    is_blocking = True  # 被测行为：run_loop 须据此卸载到 executor 线程

    def __init__(self, seconds, started, finished):
        super().__init__()
        self._seconds = seconds
        self._started = started
        self._finished = finished

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="slow_blocking",
            description="测试用阻塞工具：同步 sleep 后返回。",
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **kwargs) -> ToolResult:
        self._started.set()
        time.sleep(self._seconds)
        self._finished.set()
        return ToolResult(success=True, content={"slept": self._seconds})


class TestBlockingToolOffload:
    @pytest.mark.asyncio()
    async def test_blocking_tool_keeps_event_loop_responsive(self):
        """is_blocking=True 的工具在 executor 线程执行 —— 工具 sleep 期间，
        同一事件循环上的心跳协程持续推进（未卸载时 ticks 只有 1）。"""
        # Arrange
        agent = SageAgent()
        agent.permission_enforcer = PermissionEnforcer(
            mode=PermissionMode.WORKSPACE_WRITE,
            rules=[PermissionRule(tool_pattern="slow_blocking", decision="allow")],
            bash_validator=validate_bash,
        )
        llm = MagicMock()
        llm.chat = AsyncMock(
            side_effect=[
                LLMResponse(
                    content="",
                    finish_reason="tool_calls",
                    tool_calls=[
                        LLMToolCall(
                            id="call_block_1",
                            name="slow_blocking",
                            arguments=json.dumps({}),
                        )
                    ],
                ),
                LLMResponse(content="done after blocking call", finish_reason="stop"),
            ]
        )
        agent.llm_client = llm

        started = threading.Event()
        finished = threading.Event()
        agent.tool_registry.register(_SlowBlockingTool(0.5, started, finished))

        messages = [
            {"role": "system", "content": "You are Sage."},
            {"role": "user", "content": "run the slow tool"},
        ]

        ticks = []

        async def _heartbeat():
            while not finished.is_set():
                ticks.append(True)
                await asyncio.sleep(0.05)

        heartbeat = asyncio.create_task(_heartbeat())

        # Act
        events = [event async for event in agent.run_loop(messages, max_iterations=5)]
        await heartbeat

        # Assert — 工具确实执行过，且 sleep 期间事件循环保持响应。
        assert started.is_set()
        assert finished.is_set()
        assert any(e.state == AgentState.DONE for e in events)
        assert len(ticks) >= 3, (
            f"事件循环在阻塞工具执行期间被卡死（ticks={len(ticks)}）—— "
            "is_blocking 卸载失效"
        )
