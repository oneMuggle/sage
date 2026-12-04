"""子代理 prompt 的 fact_context 注入测试（编排闭环 M12）。"""

from __future__ import annotations

from unittest.mock import patch

import pytest

_DUMMY_PROFILE = {"system_prompt": "你是测试子 agent", "tools": []}


class _CapturingAgent:
    def __init__(self, captured):
        self._captured = captured

    async def run_loop(self, messages, max_iterations=None, llm_config=None):
        from backend.core.legacy.agent_state import AgentEvent, AgentState

        self._captured["messages"] = list(messages)
        yield AgentEvent(state=AgentState.DONE, content="ok")


@pytest.mark.asyncio()
async def test_fact_context_prepended_to_user_content():
    from backend.orchestration.models import Task
    from backend.orchestration.subagent_runner import SubagentRunner

    captured = {}
    task = Task(
        task_id="t1",
        name="T1",
        description="调研 X",
        parameters={"goal": "调研 X", "fact_context": "- sage.uses = FastAPI"},
    )
    with patch(
        "backend.orchestration.subagent_runner.get_enabled_agent",
        return_value=_DUMMY_PROFILE,
    ), patch(
        "backend.orchestration.subagent_runner.SageAgent",
        lambda **kwargs: _CapturingAgent(captured),
    ):
        result = await SubagentRunner()(task, "researcher")

    assert result["status"] == "succeeded"
    user_msg = captured["messages"][-1]["content"]
    assert "事实账本 · 规划期已确认" in user_msg
    assert "sage.uses = FastAPI" in user_msg


@pytest.mark.asyncio()
async def test_no_fact_context_keeps_prompt_unchanged():
    from backend.orchestration.models import Task
    from backend.orchestration.subagent_runner import SubagentRunner

    captured = {}
    task = Task(
        task_id="t1",
        name="T1",
        description="调研 X",
        parameters={"goal": "调研 X"},
    )
    with patch(
        "backend.orchestration.subagent_runner.get_enabled_agent",
        return_value=_DUMMY_PROFILE,
    ), patch(
        "backend.orchestration.subagent_runner.SageAgent",
        lambda **kwargs: _CapturingAgent(captured),
    ):
        await SubagentRunner()(task, "researcher")

    assert "事实账本" not in captured["messages"][-1]["content"]
