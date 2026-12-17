"""P2-V：SageAgent.run_loop 收尾验证闸门集成测试。"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.core.legacy.agent import SageAgent
from backend.core.legacy.agent_state import AgentState
from backend.core.legacy.llm_client import LLMResponse, LLMToolCall
from backend.tools.permissions import PermissionDecision

pytestmark = pytest.mark.unit


def _resp(content: str = "", tool_calls=None) -> LLMResponse:
    return LLMResponse(content=content, tool_calls=tool_calls or [])


def _call(call_id: str, name: str, args: dict) -> LLMToolCall:
    return LLMToolCall(id=call_id, name=name, arguments=json.dumps(args))


def _agent(responses, tool_contents=None) -> SageAgent:
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(side_effect=responses)
    agent._check_permission = MagicMock(
        return_value=PermissionDecision(
            allowed=True, needs_approval=False, reason="test-allow"
        )
    )
    contents = tool_contents or {}

    def _get_tool(name):
        tool = MagicMock()
        tool.execute = MagicMock(
            return_value=MagicMock(
                success=True,
                content=contents.get(name, {"ok": True}),
                error=None,
            )
        )
        return tool

    agent.tool_registry.get = MagicMock(side_effect=_get_tool)
    return agent


async def _collect(agent: SageAgent, session_id: str):
    events = []
    async for evt in agent.run_loop(
        [{"role": "user", "content": "改代码"}], session_id=session_id
    ):
        events.append(evt)
    return events


def _done_content(events) -> str:
    done_evt = next(e for e in events if e.state == AgentState.DONE)
    return done_evt.content or ""


@pytest.mark.asyncio()
async def test_code_edit_then_stop_injects_one_reminder(monkeypatch):
    monkeypatch.setenv("SAGE_VERIFY_ON_STOP", "1")
    agent = _agent(
        [
            _resp(tool_calls=[_call("c1", "write_file", {"path": "src/app.py", "content": "x"})]),
            _resp(content="草稿答案"),
            _resp(content="最终答案"),
        ]
    )

    events = await _collect(agent, "p2v-1")

    assert agent.llm_client.chat.await_count == 3
    assert _done_content(events) == "最终答案"
    # 第三次调用的消息里带有验证闸门提醒
    third_messages = agent.llm_client.chat.call_args_list[2].args[0]
    assert any(
        m.get("role") == "system" and "收尾闸门" in str(m.get("content"))
        for m in third_messages
        if isinstance(m, dict)
    )


@pytest.mark.asyncio()
async def test_prose_only_edit_does_not_trigger_reminder(monkeypatch):
    monkeypatch.setenv("SAGE_VERIFY_ON_STOP", "1")
    agent = _agent(
        [
            _resp(tool_calls=[_call("c1", "write_file", {"path": "README.md", "content": "x"})]),
            _resp(content="文档改好了"),
        ]
    )

    events = await _collect(agent, "p2v-2")

    assert agent.llm_client.chat.await_count == 2
    assert _done_content(events) == "文档改好了"


@pytest.mark.asyncio()
async def test_fresh_passing_test_does_not_trigger_reminder(monkeypatch):
    monkeypatch.setenv("SAGE_VERIFY_ON_STOP", "1")
    agent = _agent(
        [
            _resp(tool_calls=[_call("c1", "write_file", {"path": "src/app.py"})]),
            _resp(tool_calls=[_call("c2", "bash", {"command": "pytest -q"})]),
            _resp(content="完成"),
        ],
        tool_contents={"bash": {"exit_code": 0, "stdout": "ok"}},
    )

    events = await _collect(agent, "p2v-3")

    assert agent.llm_client.chat.await_count == 3
    assert _done_content(events) == "完成"


@pytest.mark.asyncio()
async def test_failing_test_triggers_reminder(monkeypatch):
    monkeypatch.setenv("SAGE_VERIFY_ON_STOP", "1")
    agent = _agent(
        [
            _resp(tool_calls=[_call("c1", "write_file", {"path": "src/app.py"})]),
            _resp(tool_calls=[_call("c2", "bash", {"command": "pytest -q"})]),
            _resp(content="草稿答案"),
            _resp(content="修正后结论"),
        ],
        tool_contents={"bash": {"exit_code": 1, "stdout": "failed"}},
    )

    events = await _collect(agent, "p2v-4")

    assert agent.llm_client.chat.await_count == 4
    assert _done_content(events) == "修正后结论"


@pytest.mark.asyncio()
async def test_non_verification_command_does_not_count_as_evidence(monkeypatch):
    monkeypatch.setenv("SAGE_VERIFY_ON_STOP", "1")
    agent = _agent(
        [
            _resp(tool_calls=[_call("c1", "write_file", {"path": "src/app.py"})]),
            _resp(tool_calls=[_call("c2", "bash", {"command": "echo hi"})]),
            _resp(content="草稿答案"),
            _resp(content="最终答案"),
        ],
        tool_contents={"bash": {"exit_code": 0, "stdout": "hi"}},
    )

    events = await _collect(agent, "p2v-5")

    assert agent.llm_client.chat.await_count == 4
    assert _done_content(events) == "最终答案"


@pytest.mark.asyncio()
async def test_env_off_disables_reminder(monkeypatch):
    monkeypatch.setenv("SAGE_VERIFY_ON_STOP", "0")
    agent = _agent(
        [
            _resp(tool_calls=[_call("c1", "write_file", {"path": "src/app.py"})]),
            _resp(content="完成"),
        ]
    )

    events = await _collect(agent, "p2v-6")

    assert agent.llm_client.chat.await_count == 2
    assert _done_content(events) == "完成"


@pytest.mark.asyncio()
async def test_reminder_fires_at_most_once_per_run(monkeypatch):
    monkeypatch.setenv("SAGE_VERIFY_ON_STOP", "1")
    agent = _agent(
        [
            _resp(tool_calls=[_call("c1", "write_file", {"path": "src/app.py"})]),
            _resp(content="第一稿"),
            _resp(content="第二稿"),
        ]
    )

    events = await _collect(agent, "p2v-7")

    assert agent.llm_client.chat.await_count == 3
    assert _done_content(events) == "第二稿"


@pytest.mark.asyncio()
async def test_edit_after_pass_becomes_stale_again(monkeypatch):
    monkeypatch.setenv("SAGE_VERIFY_ON_STOP", "1")
    agent = _agent(
        [
            _resp(tool_calls=[_call("c1", "write_file", {"path": "src/app.py"})]),
            _resp(tool_calls=[_call("c2", "bash", {"command": "pytest -q"})]),
            _resp(tool_calls=[_call("c3", "edit_file", {"path": "src/app.py"})]),
            _resp(content="草稿答案"),
            _resp(content="最终答案"),
        ],
        tool_contents={"bash": {"exit_code": 0, "stdout": "ok"}},
    )

    events = await _collect(agent, "p2v-8")

    assert agent.llm_client.chat.await_count == 5
    assert _done_content(events) == "最终答案"
