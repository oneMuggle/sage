"""子代理 prompt 的 handoff_context 注入测试（P2）。"""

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
async def test_handoff_context_prepended_to_user_content():
    from backend.orchestration.models import Task
    from backend.orchestration.subagent_runner import SubagentRunner

    captured = {}
    task = Task(
        task_id="t1",
        name="T1",
        description="调研 X",
        parameters={
            "goal": "调研 X",
            "handoff_context": "【父任务交接】用户目标：修 hook",
        },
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
    assert "父任务交接" in user_msg
    assert "修 hook" in user_msg
    assert user_msg.rstrip().endswith("调研 X")


@pytest.mark.asyncio()
async def test_no_handoff_keeps_prompt_unchanged():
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

    assert captured["messages"][-1]["content"] == "调研 X"
