"""/chat/stream 编排降级集成测试（会话 0129a189 复盘 P0-1）。

覆盖：mode=multi → 预检有产出 → Planner 只拆出 ≤1 任务时的降级路径：
- 先带 ``decompose_feedback`` 重试一次拆解；重试出 ≥2 任务 → 编排照常成立；
- 仍 ≤1 → 降级 single，但**不再静默**：scout facts / 澄清结论注入主 agent
  上下文（trailing system），并推 ``plan_progress`` decompose skipped 事件。

注：为保 ``test_chat_orchestration_stream.py``（726/800 行）不超限，新用例
另起本文件，复用其 ``_mock_plan`` / ``_stream_events`` / ``CHAT_STREAM_PATH``。
"""

from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest
from httpx import ASGITransport

from backend.main import app
from backend.tests.integration.test_chat_orchestration_stream import (
    CHAT_STREAM_PATH,
    _mock_plan,
    _stream_events,
)


def _one_task_plan(message, context=None):
    from backend.orchestration.models import Task

    return type(
        "Plan",
        (),
        {
            "plan_id": "p1",
            "team_id": "team1",
            "tasks": [
                Task(
                    task_id="t1",
                    name="任务 1",
                    description="目标：researcher",
                    parameters={"agent_hint": "researcher"},
                )
            ],
            "original_request": message,
            "reasoning": "test",
        },
    )()


def test_shared_helpers_available():
    """本文件依赖的既有 helper 形状锚点（防上游重构断链）。"""
    assert CHAT_STREAM_PATH == "/api/v1/chat/stream"
    assert callable(_mock_plan)
    assert callable(_stream_events)
    assert _one_task_plan("msg").tasks[0].task_id == "t1"


@pytest.mark.asyncio()
async def test_downgrade_retries_decompose_once_with_feedback():
    """拆解 ≤1 任务且预检有产出 → 带反馈重试一次；重试出 2 任务则编排成立。"""
    registered_tools: list = []
    decomposed_contexts: list = []

    async def mock_run_loop(messages, max_iterations=5, **kwargs):
        from backend.core.legacy.agent_state import AgentEvent, AgentState

        yield AgentEvent(state=AgentState.DONE, iteration=0, content="汇总完成")

    from backend.orchestration.models import Task

    async def two_phase_decompose(message, context=None, progress=None):
        decomposed_contexts.append(context)
        n = 1 if len(decomposed_contexts) == 1 else 2
        return type(
            "Plan",
            (),
            {
                "plan_id": "p1",
                "team_id": "team1",
                "tasks": [
                    Task(
                        task_id=f"t{i + 1}",
                        name=f"任务 {i + 1}",
                        description=f"目标：t{i + 1}",
                        parameters={"agent_hint": "researcher"},
                    )
                    for i in range(n)
                ],
                "original_request": message,
                "reasoning": "test",
            },
        )()

    async def fake_preflight(message, emit=None, session_id=None):
        return {"scout_facts": "SCOUT_FACT_MARKER 侦察事实"}

    with patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        instance = MockAgent.return_value
        instance.run_loop = mock_run_loop
        instance.tool_registry = type(
            "TR", (), {"register": lambda self, tool: registered_tools.append(tool.name)}
        )()
        instance.profile = {"tools": ["list_dir"]}

        with patch("backend.orchestration.planner.Planner") as MockPlanner:
            MockPlanner.return_value.decompose_request = two_phase_decompose
            with patch(
                "backend.orchestration.plan_preflight.run_plan_preflight",
                fake_preflight,
            ):
                async with httpx.AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://test"
                ) as ac:
                    events = await _stream_events(
                        ac,
                        {
                            "session_id": "s",
                            "message": "分析这个项目并给出优化建议",
                            "orchestration_mode": "force_multi",
                        },
                    )

    states = [e["state"] for e in events]
    assert len(decomposed_contexts) == 2, "拆解 ≤1 任务必须带反馈重试一次"
    assert "decompose_feedback" in decomposed_contexts[1]
    assert decomposed_contexts[1]["scout_facts"] == "SCOUT_FACT_MARKER 侦察事实"
    assert "task_plan" in states, "重试拆出 2 任务 → 编排成立"
    plan_event = next(e for e in events if e["state"] == "task_plan")
    assert len(plan_event["plan"]) == 2
    assert "dispatch_subagents" in registered_tools


@pytest.mark.asyncio()
async def test_downgrade_injects_preflight_facts_into_single_context():
    """降级 single 不静默：预检事实/澄清注入主上下文 + 推 decompose skipped 事件。"""
    registered_tools: list = []
    captured_messages: list = []
    decompose_calls: list = []

    async def mock_run_loop(messages, max_iterations=5, **kwargs):
        from backend.core.legacy.agent_state import AgentEvent, AgentState

        captured_messages.extend(messages)
        yield AgentEvent(state=AgentState.DONE, iteration=0, content="单任务输出")

    async def always_one_task(message, context=None, progress=None):
        decompose_calls.append(context)
        return _one_task_plan(message, context)

    async def fake_preflight(message, emit=None, session_id=None):
        return {
            "clarifications": ["问: 关注哪些方面？\n用户已回答:\n- 性能"],
            "scout_facts": "SCOUT_FACT_MARKER 侦察事实正文",
            "scout_facts_detail": {
                "facts": [
                    {"text": "SCOUT_FACT_MARKER 侦察事实正文", "source": "README.md"}
                ],
                "fact_count": 1,
                "truncated": False,
                "sections": [],
            },
        }

    with patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        instance = MockAgent.return_value
        instance.run_loop = mock_run_loop
        instance.tool_registry = type(
            "TR", (), {"register": lambda self, tool: registered_tools.append(tool.name)}
        )()
        instance.profile = {"tools": ["list_dir"]}

        with patch("backend.orchestration.planner.Planner") as MockPlanner:
            MockPlanner.return_value.decompose_request = always_one_task
            with patch(
                "backend.orchestration.plan_preflight.run_plan_preflight",
                fake_preflight,
            ):
                async with httpx.AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://test"
                ) as ac:
                    events = await _stream_events(
                        ac,
                        {
                            "session_id": "s",
                            "message": "分析这个项目并给出优化建议",
                            "orchestration_mode": "force_multi",
                        },
                    )

    states = [e["state"] for e in events]
    assert "task_plan" not in states
    assert "dispatch_subagents" not in registered_tools
    assert len(decompose_calls) == 2, "降级前必须重试过一次拆解"

    all_text = "\n".join(str(m.get("content") or "") for m in captured_messages)
    assert "SCOUT_FACT_MARKER" in all_text, "预检侦察事实必须注入主 agent 上下文"
    assert "关注哪些方面" in all_text, "澄清结论必须注入主 agent 上下文"

    progress_payloads = [
        e.get("plan_progress", {})
        for e in events
        if e.get("state") == "plan_progress"
    ]
    assert any(
        p.get("stage") == "decompose"
        and p.get("status") == "skipped"
        and "降级" in p.get("text", "")
        for p in progress_payloads
    ), f"降级必须推进度事件（不静默），实际 plan_progress={progress_payloads}"


@pytest.mark.asyncio()
async def test_no_preflight_output_skips_retry_and_injection():
    """review H1：预检无产出（None→{}，但 path_probe 恒写入）不得触发重试/注入。"""
    captured_messages: list = []
    decompose_calls: list = []

    async def mock_run_loop(messages, max_iterations=5, **kwargs):
        from backend.core.legacy.agent_state import AgentEvent, AgentState

        captured_messages.extend(messages)
        yield AgentEvent(state=AgentState.DONE, iteration=0, content="单任务输出")

    async def always_one_task(message, context=None, progress=None):
        decompose_calls.append(context)
        return _one_task_plan(message, context)

    async def fake_preflight(message, emit=None, session_id=None):
        return None

    with patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        instance = MockAgent.return_value
        instance.run_loop = mock_run_loop
        instance.tool_registry = type(
            "TR", (), {"register": lambda self, tool: None}
        )()
        instance.profile = {"tools": ["list_dir"]}

        with patch("backend.orchestration.planner.Planner") as MockPlanner:
            MockPlanner.return_value.decompose_request = always_one_task
            with patch(
                "backend.orchestration.plan_preflight.run_plan_preflight",
                fake_preflight,
            ):
                async with httpx.AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://test"
                ) as ac:
                    events = await _stream_events(
                        ac,
                        {
                            "session_id": "s",
                            "message": "我有个问题",
                            "orchestration_mode": "force_multi",
                        },
                    )

    assert len(decompose_calls) == 1, "预检无产出时不得重试拆解"
    all_text = "\n".join(str(m.get("content") or "") for m in captured_messages)
    assert "编排预检产出" not in all_text, "预检无产出不得注入预检块"
    progress_payloads = [
        e.get("plan_progress", {})
        for e in events
        if e.get("state") == "plan_progress"
    ]
    assert any(
        p.get("stage") == "decompose"
        and p.get("status") == "skipped"
        and "降级" in p.get("text", "")
        and "已注入" not in p.get("text", "")
        for p in progress_payloads
    ), f"降级事件必须仍推送且标注未注入，实际={progress_payloads}"


@pytest.mark.asyncio()
async def test_decompose_exception_does_not_retry():
    """review H2：首次拆解抛异常已降级 → 不得再重试（mode != multi）。"""
    decompose_calls: list = []

    async def mock_run_loop(messages, max_iterations=5, **kwargs):
        from backend.core.legacy.agent_state import AgentEvent, AgentState

        yield AgentEvent(state=AgentState.DONE, iteration=0, content="单任务输出")

    async def boom_decompose(message, context=None, progress=None):
        decompose_calls.append(context)
        raise RuntimeError("llm boom")

    async def fake_preflight(message, emit=None, session_id=None):
        return {"scout_facts": "SCOUT_FACT_MARKER 侦察事实"}

    with patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        instance = MockAgent.return_value
        instance.run_loop = mock_run_loop
        instance.tool_registry = type(
            "TR", (), {"register": lambda self, tool: None}
        )()
        instance.profile = {"tools": ["list_dir"]}

        with patch("backend.orchestration.planner.Planner") as MockPlanner:
            MockPlanner.return_value.decompose_request = boom_decompose
            with patch(
                "backend.orchestration.plan_preflight.run_plan_preflight",
                fake_preflight,
            ):
                async with httpx.AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://test"
                ) as ac:
                    events = await _stream_events(
                        ac,
                        {
                            "session_id": "s",
                            "message": "分析这个项目并给出优化建议",
                            "orchestration_mode": "force_multi",
                        },
                    )

    assert len(decompose_calls) == 1, "拆解异常已降级，不得再触发重试"
    states = [e["state"] for e in events]
    assert "task_plan" not in states


@pytest.mark.asyncio()
async def test_downgrade_injects_session_references_when_preflight_none(monkeypatch):
    """review H2：预检返回 None 时降级块仍注入相关历史会话（session_references）。"""
    captured_messages: list = []

    async def mock_run_loop(messages, max_iterations=5, **kwargs):
        from backend.core.legacy.agent_state import AgentEvent, AgentState

        captured_messages.extend(messages)
        yield AgentEvent(state=AgentState.DONE, iteration=0, content="单任务输出")

    async def always_one_task(message, context=None, progress=None):
        return _one_task_plan(message, context)

    async def fake_preflight(message, emit=None, session_id=None):
        return None

    from backend.orchestration.session_reference import (
        SessionReference,
        SessionReferenceResolver,
    )

    ref = SessionReference(
        session_id="old-1",
        title="旧会话结论",
        created_at="",
        score=1.0,
        snippet="旧摘要文本",
    )
    monkeypatch.setattr(
        SessionReferenceResolver, "resolve", lambda self, query, limit=3: [ref]
    )

    with patch("backend.api.legacy_routes.SageAgent") as MockAgent:
        instance = MockAgent.return_value
        instance.run_loop = mock_run_loop
        instance.tool_registry = type(
            "TR", (), {"register": lambda self, tool: None}
        )()
        instance.profile = {"tools": ["list_dir"]}

        with patch("backend.orchestration.planner.Planner") as MockPlanner:
            MockPlanner.return_value.decompose_request = always_one_task
            with patch(
                "backend.orchestration.plan_preflight.run_plan_preflight",
                fake_preflight,
            ):
                async with httpx.AsyncClient(
                    transport=ASGITransport(app=app), base_url="http://test"
                ) as ac:
                    events = await _stream_events(
                        ac,
                        {
                            "session_id": "s",
                            "message": "分析这个项目并给出优化建议",
                            "orchestration_mode": "force_multi",
                        },
                    )

    states = [e["state"] for e in events]
    assert "task_plan" not in states
    all_text = "\n".join(str(m.get("content") or "") for m in captured_messages)
    assert "相关历史会话" in all_text
    assert "旧会话结论" in all_text
    assert "old-1" in all_text
