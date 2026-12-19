"""
agent.run_loop() 状态机测试

验证 SageAgent.run_loop():
1. LLM 返回纯文本时，状态机经过 THINKING → DONE
2. LLM 返回工具调用时，状态机经过 THINKING → ACTING → OBSERVING → THINKING → DONE
3. max_iterations 限制：超过时发出 FAILED 事件
4. 工具成功 / 失败 / 不存在 / 抛异常 四种路径
5. LLM 异常透传（不会被吞为 FAILED 事件）
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.errors import LLMError, LLMErrorType
from backend.core.exceptions import AgentError
from backend.core.legacy.agent import SageAgent
from backend.core.legacy.agent_state import AgentState
from backend.core.legacy.llm_client import LLMResponse, LLMToolCall
from backend.tools.base import ToolResult

pytestmark = pytest.mark.unit


def _make_response(content: str = "", tool_calls: list = None) -> LLMResponse:
    return LLMResponse(
        content=content,
        tool_calls=tool_calls or [],
    )


@pytest.mark.asyncio()
async def test_run_loop_returns_done_when_no_tool_call():
    """LLM 返回纯文本时，状态机经过 THINKING → DONE。"""
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(return_value=_make_response(content="你好"))

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "hi"}]):
        events.append(evt)

    states = [e.state for e in events]
    assert AgentState.THINKING in states
    assert AgentState.DONE in states
    done_evt = next(e for e in events if e.state == AgentState.DONE)
    assert done_evt.content == "你好"


@pytest.mark.asyncio()
async def test_run_loop_executes_tool_and_observes():
    """LLM 返回工具调用时，状态机经过 THINKING → ACTING → OBSERVING → THINKING → DONE。"""
    tool_call = LLMToolCall(
        id="call_1",
        name="list_dir",
        arguments='{"expression": "1+1"}',
    )
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[tool_call]),
            _make_response(content="答案是 2"),
        ]
    )

    # 替换 tool_registry.get
    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(
        return_value=MagicMock(
            success=True,
            content={"result": 2},
            error=None,
        )
    )
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "1+1 等于几"}]):
        events.append(evt)

    states = [e.state for e in events]
    assert AgentState.ACTING in states
    assert AgentState.OBSERVING in states
    assert AgentState.DONE in states


@pytest.mark.asyncio()
async def test_run_loop_respects_max_iterations():
    """max_iterations=2 时，应发出 FAILED。"""
    tool_call = LLMToolCall(id="c", name="list_dir", arguments="{}")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(return_value=_make_response(tool_calls=[tool_call]))

    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(return_value=MagicMock(success=True, content={}, error=None))
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "x"}], max_iterations=2):
        events.append(evt)

    failed = [e for e in events if e.state == AgentState.FAILED]
    assert len(failed) == 1
    # 2026-10-22: 错误串携带生效上限，前端据此提示用户该调到多少
    # 2026-10-29: 追加 source=，让前端能指出该去哪个设置项调；
    #             无 profile 且无 agent_id 时省略 agent= 字段
    # 2026-11-05: 追加 reason=，说明预算为何停止（fixed_budget = 固定模式硬上限）
    assert failed[0].error == (
        "max_iterations_exceeded (limit=2, source=explicit, reason=fixed_budget)"
    )


@pytest.mark.asyncio()
@pytest.mark.parametrize(
    ("profile", "label"),
    [(None, "无 profile"), ({}, "profile 缺 max_iterations 键")],
)
async def test_run_loop_default_budget_is_10(profile, label):
    """OrchSettings 不可读且 profile 无该键 → 兜底 10。

    2026-10-20 起 max_iterations 优先级链为：
    显式参数 > OrchSettings（UI 可配） > AgentProfile > DEFAULT_MAX_ITERATIONS(10)。
    本测试锁定链尾的异常降级路径 —— OrchSettings 读取失败时仍应兜底 10，
    而不是静默砍半预算。
    """
    tool_call = LLMToolCall(id="c", name="list_dir", arguments="{}")
    agent = SageAgent()
    agent.profile = profile
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(return_value=_make_response(tool_calls=[tool_call]))

    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(return_value=MagicMock(success=True, content={}, error=None))
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    with patch(
        "backend.orchestration.orch_settings.load_orch_settings",
        side_effect=RuntimeError("settings unavailable"),
    ):
        events = [evt async for evt in agent.run_loop([{"role": "user", "content": "x"}])]

    failed = [e for e in events if e.state == AgentState.FAILED]
    assert len(failed) == 1, label
    # FAILED 事件的 iteration 字段携带生效的上限
    assert failed[0].iteration == 10, label
    # LLM 调用 10 次预算步 + 1 次判定轮（2026-11-05 M3：撞上限先给模型
    # 一次收尾机会，模型仍调工具才判失败）
    assert agent.llm_client.chat.await_count == 11, label


@pytest.mark.asyncio()
async def test_run_loop_uses_orch_settings_max_iterations():
    """OrchSettings.max_iterations 生效 → 覆盖 AgentProfile 的值。

    UI 可配旋钮优先于 profile 硬编码：用户在设置页把上限调高后，
    不应被 profile 里的旧值压回去。
    """
    tool_call = LLMToolCall(id="c", name="list_dir", arguments="{}")
    agent = SageAgent()
    agent.profile = {"max_iterations": 3}
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(return_value=_make_response(tool_calls=[tool_call]))

    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(return_value=MagicMock(success=True, content={}, error=None))
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    # budget_mode="fixed" —— 本条测的是 fixed 模式下的上限优先级链
    # （2026-11-04 budgetMode 引入后，缺省 auto 会忽略 max_iterations）。
    settings_stub = SimpleNamespace(max_iterations=7, budget_mode="fixed")
    with patch(
        "backend.orchestration.orch_settings.load_orch_settings",
        return_value=settings_stub,
    ):
        events = [evt async for evt in agent.run_loop([{"role": "user", "content": "x"}])]

    failed = [e for e in events if e.state == AgentState.FAILED]
    assert len(failed) == 1
    assert failed[0].iteration == 7
    # 7 次预算步 + 1 次判定轮
    assert agent.llm_client.chat.await_count == 8


@pytest.mark.asyncio()
async def test_run_loop_failed_event_names_agent_and_source():
    """profile 路径下 FAILED 错误串应带 agent=<id> + source=profile。

    2026-10-29: 用户看到「达到迭代上限 10 次」时不知道是哪个 Agent 的哪个
    配置打满的 —— 带上 agent/source 后前端才能渲染
    「「写作助手」（上限来源：Agent 默认配置）」并指向 Agent 编辑面板。
    """
    tool_call = LLMToolCall(id="c", name="loop", arguments="{}")
    agent = SageAgent()
    agent.profile = {"id": "writer", "max_iterations": 2}
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(return_value=_make_response(tool_calls=[tool_call]))

    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(return_value=MagicMock(success=True, content={}, error=None))
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    # orch.global = 0 → 优先级链落到 profile 分支（fixed 模式才读 max_iterations）
    with patch(
        "backend.orchestration.orch_settings.load_orch_settings",
        return_value=SimpleNamespace(max_iterations=0, budget_mode="fixed"),
    ):
        events = [evt async for evt in agent.run_loop([{"role": "user", "content": "x"}])]

    failed = [e for e in events if e.state == AgentState.FAILED]
    assert len(failed) == 1
    assert (
        failed[0].error
        == "max_iterations_exceeded "
        "(limit=2, agent=writer, source=profile, reason=fixed_budget)"
    )


# =============================================================================
# PG1.1 扩展测试 (Task 1.1.2): 工具调用 / 错误恢复 / 边界路径
# =============================================================================


@pytest.mark.asyncio()
async def test_run_loop_tool_success_yields_observation_with_content():
    """工具调用成功:THINKING → ACTING → OBSERVING(带 tool_result) → THINKING → DONE。"""
    tool_call = LLMToolCall(
        id="call_ok",
        name="list_dir",
        arguments='{"expression": "2+2"}',
    )
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[tool_call]),
            _make_response(content="答案是 4"),
        ]
    )

    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(
        return_value=MagicMock(
            success=True,
            content={"result": 4},
            error=None,
        )
    )
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "2+2=?"}]):
        events.append(evt)

    # 必须有 ACTING 和 OBSERVING
    acting = next(e for e in events if e.state == AgentState.ACTING)
    observing = next(e for e in events if e.state == AgentState.OBSERVING)

    # ACTING 携带 tool_call
    assert acting.tool_call is not None
    assert acting.tool_call.name == "list_dir"

    # OBSERVING 携带 tool_call 和 tool_result
    assert observing.tool_call is not None
    assert observing.tool_result is not None
    assert observing.tool_result.is_error is False
    assert observing.tool_result.tool_call_id == "call_ok"

    # OBSERVING 后回到 THINKING 然后 DONE
    states = [e.state for e in events]
    assert states[-1] == AgentState.DONE
    obs_idx = states.index(AgentState.OBSERVING)
    assert AgentState.THINKING in states[obs_idx + 1 :]

    # 工具被以正确参数调用
    mock_tool.execute.assert_called_once_with(expression="2+2")


@pytest.mark.asyncio()
async def test_run_loop_tool_returns_error_observation_continues():
    """工具返回 success=False → 标记 is_error=True 但不进入 FAILED,继续 THINKING 循环。"""
    tool_call = LLMToolCall(
        id="call_err",
        name="list_dir",
        arguments='{"expression": "bad"}',
    )
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[tool_call]),
            _make_response(content="工具报错,我换个方式回答"),
        ]
    )

    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(
        return_value=MagicMock(
            success=False,
            content=None,
            error="除数不能为零",
        )
    )
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "x"}]):
        events.append(evt)

    # 没有 FAILED 事件(单次迭代内完成)
    failed = [e for e in events if e.state == AgentState.FAILED]
    assert failed == []

    # OBSERVING 携带 is_error=True
    observing = next(e for e in events if e.state == AgentState.OBSERVING)
    assert observing.tool_result.is_error is True
    # 错误信息被序列化
    assert "除数不能为零" in observing.tool_result.content

    # 最后是 DONE(LLM 给了最终回答)
    assert events[-1].state == AgentState.DONE


@pytest.mark.asyncio()
async def test_run_loop_tool_not_found_marks_error_and_continues():
    """工具不存在 → result_content 标记错误,继续循环(不抛异常)。"""
    tool_call = LLMToolCall(
        id="call_missing",
        name="nonexistent_tool",
        arguments="{}",
    )
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[tool_call]),
            _make_response(content="该工具不可用,直接回答"),
        ]
    )
    # 工具注册表找不到
    agent.tool_registry.get = MagicMock(return_value=None)

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "hi"}]):
        events.append(evt)

    observing = next(e for e in events if e.state == AgentState.OBSERVING)
    assert observing.tool_result.is_error is True
    assert "工具不存在" in observing.tool_result.content
    assert "nonexistent_tool" in observing.tool_result.content
    # 没 FAILED,正常收尾
    assert events[-1].state == AgentState.DONE


@pytest.mark.asyncio()
async def test_run_loop_tool_raises_exception_is_caught():
    """工具 execute() 抛异常 → 内部 try/except 捕获,is_error=True,继续循环。"""
    tool_call = LLMToolCall(
        id="call_exc",
        name="boom",
        arguments="{}",
    )
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[tool_call]),
            _make_response(content="降级回答"),
        ]
    )

    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(side_effect=RuntimeError("工具内部炸了"))
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "x"}]):
        events.append(evt)

    observing = next(e for e in events if e.state == AgentState.OBSERVING)
    assert observing.tool_result.is_error is True
    assert "工具内部炸了" in observing.tool_result.content
    assert events[-1].state == AgentState.DONE


@pytest.mark.asyncio()
async def test_run_loop_malformed_tool_arguments_return_error_to_llm():
    """LLM 返回的 tool_call.arguments 是非 JSON 字符串时,不再静默降级 {} 执行
    （L7）——改为 is_error 工具结果回传 LLM,工具不执行,循环正常收敛 DONE。"""
    tool_call = LLMToolCall(
        id="call_bad_json",
        name="noop",
        arguments="not-valid-json{{{",
    )
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[tool_call]),
            _make_response(content="done"),
        ]
    )

    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(
        return_value=MagicMock(
            success=True,
            content={"ok": True},
            error=None,
        )
    )
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    events = []
    messages = [{"role": "user", "content": "x"}]
    async for evt in agent.run_loop(messages):
        events.append(evt)

    # 不应抛 JSONDecodeError,正常收敛到 DONE
    assert events[-1].state == AgentState.DONE
    # L7: 工具不执行（原行为是静默用空 dict 调用）
    mock_tool.execute.assert_not_called()
    # 观察事件携带 is_error 结果,内容说明参数非法
    observing = [e for e in events if e.state == AgentState.OBSERVING and e.tool_result]
    assert observing
    assert observing[0].tool_result.is_error
    assert "不是合法 JSON" in observing[0].tool_result.content
    # tool 消息回传进上下文,LLM 可修正重试
    tool_messages = [m for m in messages if m.get("role") == "tool"]
    assert len(tool_messages) == 1


@pytest.mark.asyncio()
async def test_run_loop_llm_empty_content_yields_done_with_empty_string(monkeypatch):
    """LLM 返回空 content 且无 tool_call → 直接 DONE,content 为空串。

    注: B1 空响应守卫（test_agent_loop_guards.py）默认开启重试; 本测试
    显式关闭守卫, 固化禁用路径的旧行为（SAGE_EMPTY_RESPONSE_MAX_RETRIES=0）。
    """
    monkeypatch.setenv("SAGE_EMPTY_RESPONSE_MAX_RETRIES", "0")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(return_value=_make_response(content=""))

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "x"}]):
        events.append(evt)

    # 只有 THINKING → DONE 两个事件
    assert [e.state for e in events] == [AgentState.THINKING, AgentState.DONE]
    done = events[-1]
    assert done.content == ""


@pytest.mark.asyncio()
async def test_run_loop_max_iterations_exceeded_yields_failed_event():
    """max_iterations=1 且 LLM 持续返回 tool_call → 第 1 次迭代后发出 FAILED 事件。

    注:实际行为是发出 FAILED(不是 DONE)。plan 写 DONE 是笔误,以代码为准。
    """
    tool_call = LLMToolCall(id="c", name="loop", arguments="{}")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(return_value=_make_response(tool_calls=[tool_call]))

    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(return_value=MagicMock(success=True, content={}, error=None))
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "x"}], max_iterations=1):
        events.append(evt)

    # 序列应包含:THINKING, ACTING, OBSERVING, FAILED
    states = [e.state for e in events]
    assert AgentState.FAILED in states
    failed = next(e for e in events if e.state == AgentState.FAILED)
    assert failed.error == (
        "max_iterations_exceeded (limit=1, source=explicit, reason=fixed_budget)"
    )
    # FAILED 后不应有 DONE
    failed_idx = states.index(AgentState.FAILED)
    assert AgentState.DONE not in states[failed_idx + 1 :]


@pytest.mark.asyncio()
async def test_run_loop_final_step_completion_yields_done():
    """撞上限时先发判定轮：模型直接给出最终答案 → DONE 而非 FAILED。

    2026-11-05 M3：此前上限检查先 break，模型永远没机会收尾，导致
    「任务确实完成却报达到上限」的伪失败。判定轮向 messages 注入收尾
    提醒，不改变生效上限（FAILED 的 limit= 仍等于配置值）。
    """
    tool_call = LLMToolCall(id="c", name="loop", arguments="{}")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(tool_calls=[tool_call]),
            _make_response(content="任务已完成，总结如下"),
        ]
    )

    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(return_value=MagicMock(success=True, content={}, error=None))
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "x"}], max_iterations=1):
        events.append(evt)

    states = [e.state for e in events]
    assert AgentState.FAILED not in states
    assert states[-1] == AgentState.DONE
    assert events[-1].content == "任务已完成，总结如下"
    # 判定轮的 LLM 调用前已注入收尾 system 提醒
    second_messages = agent.llm_client.chat.await_args_list[1].args[0]
    assert any(
        m.get("role") == "system" and "已达当前迭代上限" in str(m.get("content", ""))
        for m in second_messages
    )


@pytest.mark.asyncio()
async def test_run_loop_llm_exception_propagates_without_being_swallowed():
    """LLM 抛 LLMError 时不会被 run_loop 捕获,直接向上传播(由 chat() 统一处理)。

    注:plan 写 "state FAILED + re-raise" 是预期外的设计,实际行为是直接透传。
    """
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(side_effect=LLMError(LLMErrorType.RATE_LIMITED, "too fast"))

    async def _consume():
        async for _ in agent.run_loop([{"role": "user", "content": "x"}]):
            pass

    with pytest.raises(LLMError) as exc_info:
        await _consume()

    assert exc_info.value.type == LLMErrorType.RATE_LIMITED


@pytest.mark.asyncio()
async def test_run_loop_raises_agent_error_when_llm_client_unset():
    """self.llm_client is None 时,run_loop 启动就抛 AgentError,不发任何事件。"""
    agent = SageAgent()
    # 显式置为 None,模拟未配置 LLM 的场景
    agent.llm_client = None

    async def _consume():
        async for _ in agent.run_loop([{"role": "user", "content": "x"}]):
            pass

    with pytest.raises(AgentError, match="LLM 未配置"):
        await _consume()


@pytest.mark.asyncio()
async def test_run_loop_appends_tool_message_to_messages_in_place():
    """run_loop 应当在原 messages 列表中追加 tool 消息(供下一轮 LLM 看到工具结果)。"""
    tool_call = LLMToolCall(id="c1", name="calc", arguments="{}")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[tool_call]),
            _make_response(content="final"),
        ]
    )

    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(
        return_value=MagicMock(success=True, content={"v": 1}, error=None)
    )
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    messages = [{"role": "user", "content": "x"}]
    async for _ in agent.run_loop(messages):
        pass

    # 应追加:assistant(tool_calls) → tool → assistant(content="final")
    roles = [m["role"] for m in messages]
    assert "tool" in roles
    tool_msg = next(m for m in messages if m["role"] == "tool")
    assert tool_msg["tool_call_id"] == "c1"


@pytest.mark.asyncio()
async def test_run_loop_prefers_tool_result_output_over_content():
    """Machine-readable ToolResult.output must reach the next tool message."""
    tool_call = LLMToolCall(id="c-output", name="memory_save", arguments="{}")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[tool_call]),
            _make_response(content="done"),
        ]
    )
    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(
        return_value=ToolResult(
            success=True,
            content={"memory_id": "mem-content"},
            output="mem-output",
        )
    )
    agent.tool_registry.get = MagicMock(return_value=mock_tool)
    messages = [{"role": "user", "content": "save"}]

    async for _ in agent.run_loop(messages):
        pass

    tool_message = next(message for message in messages if message["role"] == "tool")
    assert tool_message["content"] == '"mem-output"'


@pytest.mark.asyncio()
async def test_run_loop_falls_back_to_tool_result_content_when_output_is_none():
    """旧 ToolResult 未设置 output 时仍把 content 传给下一轮 LLM。"""
    tool_call = LLMToolCall(id="c-content-none", name="legacy", arguments="{}")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[tool_call]),
            _make_response(content="done"),
        ]
    )
    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(
        return_value=ToolResult(
            success=True,
            content={"legacy": "ok"},
            output=None,
        )
    )
    agent.tool_registry.get = MagicMock(return_value=mock_tool)
    messages = [{"role": "user", "content": "legacy"}]

    async for _ in agent.run_loop(messages):
        pass

    tool_message = next(message for message in messages if message["role"] == "tool")
    assert json.loads(tool_message["content"]) == {"legacy": "ok"}


@pytest.mark.asyncio()
async def test_run_loop_falls_back_to_legacy_tool_result_content():
    """Legacy result objects without output remain compatible."""
    tool_call = LLMToolCall(id="c-content", name="legacy", arguments="{}")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[tool_call]),
            _make_response(content="done"),
        ]
    )
    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(
        return_value=MagicMock(success=True, content={"legacy": "ok"}, error=None)
    )
    agent.tool_registry.get = MagicMock(return_value=mock_tool)
    messages = [{"role": "user", "content": "legacy"}]

    async for _ in agent.run_loop(messages):
        pass

    tool_message = next(message for message in messages if message["role"] == "tool")
    assert json.loads(tool_message["content"]) == {"legacy": "ok"}


@pytest.mark.asyncio()
async def test_run_loop_tool_with_non_typed_result_serializes_via_default():
    """工具返回非 success/content 对象(例如裸 str)时,走 default=str 序列化路径。"""
    tool_call = LLMToolCall(id="c1", name="weird", arguments="{}")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[tool_call]),
            _make_response(content="done"),
        ]
    )

    # 工具返回裸字符串(无 success/content 属性)
    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(return_value="plain string result")
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "x"}]):
        events.append(evt)

    observing = next(e for e in events if e.state == AgentState.OBSERVING)
    # 非 success/content 形态时,is_error 默认为 False
    assert observing.tool_result.is_error is False
    assert "plain string result" in observing.tool_result.content


@pytest.mark.asyncio()
async def test_run_loop_handles_multiple_tool_calls_in_one_iteration():
    """单轮 LLM 响应包含多个 tool_call 时,每个都应被独立执行 + 观察。"""
    tc1 = LLMToolCall(id="c1", name="a", arguments="{}")
    tc2 = LLMToolCall(id="c2", name="b", arguments="{}")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[tc1, tc2]),
            _make_response(content="done"),
        ]
    )

    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(return_value=MagicMock(success=True, content={}, error=None))
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "x"}]):
        events.append(evt)

    # 应有 2 次 ACTING + 2 次 OBSERVING
    assert sum(1 for e in events if e.state == AgentState.ACTING) == 2
    assert sum(1 for e in events if e.state == AgentState.OBSERVING) == 2
    # 工具被调用 2 次
    assert mock_tool.execute.call_count == 2
    assert events[-1].state == AgentState.DONE


# =============================================================================
# I3: llm_config 透传 — /chat/stream producer 需要 per-request LLM 配置
# =============================================================================


@pytest.mark.asyncio()
async def test_run_loop_accepts_llm_config_and_uses_it_when_no_default_client():
    """agent.llm_client is None 时,run_loop 收到 llm_config 应该用新 client 而不是抛 AgentError。

    背景:后端 /chat/stream producer 把请求体里的 api_key/api_url 装成 llm_config,
    但原本的 run_loop 签名不接 llm_config,导致 agent 用的是实例化时为 None 的 client。
    这个测试锁定 run_loop 新增 llm_config 参数的行为。
    """
    from backend.core.legacy.llm_client import LLMConfig

    agent = SageAgent()
    # 模拟"未配置 LLM" 的 agent
    agent.llm_client = None

    llm_config = {
        "provider": "custom",
        "api_key": "sk-test",
        "base_url": "https://example.com/v1",
        "model": "test-model",
        "temperature": 0.5,
    }

    # spy: 替换 LLMClient 以便观察传进来的 config
    captured = {}

    def fake_llm_client_factory(config):
        captured["config"] = config
        mock_client = MagicMock()
        mock_client.chat = AsyncMock(return_value=_make_response(content="hi"))
        return mock_client

    # monkey-patch LLMClient (agent.py 内部引用)
    with patch("backend.core.legacy.agent.LLMClient", side_effect=fake_llm_client_factory):
        events = []
        async for evt in agent.run_loop([{"role": "user", "content": "hi"}], llm_config=llm_config):
            events.append(evt)

    # 关键断言 1: 用传入的 config 建了 client(不再是 None)
    assert isinstance(captured["config"], LLMConfig)
    assert captured["config"].api_key == "sk-test"
    assert captured["config"].base_url == "https://example.com/v1"
    assert captured["config"].model == "test-model"

    # 关键断言 2: 跑通了 (没抛 AgentError)
    assert events[-1].state == AgentState.DONE
    assert events[-1].content == "hi"


@pytest.mark.asyncio()
async def test_run_loop_restores_original_llm_client_after_llm_config_call():
    """传入 llm_config 临时替换 client,跑完后必须恢复(不污染 agent 实例)。

    不然多次调用 run_loop(llm_config=...) 会让 agent 状态在请求间泄漏,
    比如第一次请求改了 base_url,第二次没传 llm_config 也会用错的 client。
    """
    agent = SageAgent()
    # 原始 client(用 MagicMock 模拟)
    original_client = MagicMock()
    original_client.chat = AsyncMock(return_value=_make_response(content="orig"))
    agent.llm_client = original_client

    temp_client = MagicMock()
    temp_client.chat = AsyncMock(return_value=_make_response(content="temp"))

    def fake_llm_client_factory(config):
        return temp_client

    with patch("backend.core.legacy.agent.LLMClient", side_effect=fake_llm_client_factory):
        # 第一次调用: 传 llm_config
        events1 = []
        async for evt in agent.run_loop(
            [{"role": "user", "content": "x"}],
            llm_config={"provider": "custom", "api_key": "k", "model": "m"},
        ):
            events1.append(evt)

        # 跑完后: 应该是 original client 被恢复
        assert (
            agent.llm_client is original_client
        ), f"run_loop 没恢复原始 client: 变成了 {agent.llm_client!r}"

        # 第二次调用: 不传 llm_config
        events2 = []
        async for evt in agent.run_loop([{"role": "user", "content": "y"}]):
            events2.append(evt)

    # 第二次应该用 original client
    assert events2[-1].content == "orig"
    original_client.chat.assert_awaited()


@pytest.mark.asyncio()
async def test_run_loop_raises_agent_error_when_no_client_and_no_llm_config():
    """self.llm_client is None 且调用方没传 llm_config → 仍然抛 AgentError(向后兼容)。

    回归保护:即便加了 llm_config 支持,默认行为不能变 — 没人传 LLM 配置时
    应该清晰报错,而不是静默退化。
    """
    agent = SageAgent()
    agent.llm_client = None

    async def _consume():
        async for _ in agent.run_loop([{"role": "user", "content": "x"}]):
            pass

    with pytest.raises(AgentError, match="LLM 未配置"):
        await _consume()


# =============================================================================
# Reasoning/Thinking 内容展示测试
# =============================================================================


def _make_response_with_reasoning(
    content: str = "", reasoning_content: Optional[str] = None, tool_calls: list = None
) -> LLMResponse:
    """创建包含 reasoning_content 的 LLM 响应。"""
    return LLMResponse(
        content=content,
        reasoning_content=reasoning_content,
        tool_calls=tool_calls or [],
    )


@pytest.mark.asyncio()
async def test_run_loop_yields_reasoning_event_when_llm_returns_reasoning():
    """LLM 返回 reasoning_content 时，run_loop 应 yield REASONING 事件。"""
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        return_value=_make_response_with_reasoning(
            content="答案是 42",
            reasoning_content="让我思考一下：6 * 7 = 42",
        )
    )

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "6*7=?"}]):
        events.append(evt)

    states = [e.state for e in events]
    # 应该有 REASONING 状态
    assert AgentState.REASONING in states, f"States: {states}"

    # REASONING 事件应携带 reasoning 内容
    reasoning_evt = next(e for e in events if e.state == AgentState.REASONING)
    assert reasoning_evt.reasoning == "让我思考一下：6 * 7 = 42"

    # 最终应有 DONE 状态
    assert AgentState.DONE in states
    done_evt = next(e for e in events if e.state == AgentState.DONE)
    assert done_evt.content == "答案是 42"


@pytest.mark.asyncio()
async def test_run_loop_no_reasoning_event_when_llm_returns_no_reasoning():
    """LLM 不返回 reasoning_content 时，run_loop 不应 yield REASONING 事件。"""
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        return_value=_make_response_with_reasoning(
            content="你好",
            reasoning_content=None,  # 没有 reasoning
        )
    )

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "hi"}]):
        events.append(evt)

    states = [e.state for e in events]
    # 不应该有 REASONING 状态
    assert AgentState.REASONING not in states, f"States: {states}"

    # 应该有 THINKING 和 DONE
    assert AgentState.THINKING in states
    assert AgentState.DONE in states


# =============================================================================
# B1: run 内工具结果上下文预算
# =============================================================================


def _tool_messages(llm_mock) -> list:
    """从第二次 LLM 调用的实参里取 role=tool 的消息列表。"""
    second_call = llm_mock.chat.call_args_list[1]
    return [m for m in second_call.args[0] if m.get("role") == "tool"]


@pytest.mark.asyncio()
async def test_run_loop_truncates_oversized_tool_result_in_context(monkeypatch, tmp_path):
    """超过 SAGE_TOOL_RESULT_CAP_CHARS 的工具结果在 LLM 上下文中被截断。

    UI 事件 (AgentEvent.tool_result.content) 保留全文; 进 LLM 的 tool
    消息截断并附占位说明 —— 否则 read_file(上限 5MiB) 一类的大结果会在
    后续每轮迭代重复全额发送。
    """
    monkeypatch.setenv("SAGE_TOOL_RESULT_CAP_CHARS", "200")
    monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))

    big_text = "x" * 5000
    tool_call = LLMToolCall(id="call_big", name="read_file", arguments="{}")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[tool_call]),
            _make_response(content="done"),
        ]
    )
    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(
        return_value=MagicMock(success=True, content=big_text, error=None)
    )
    agent.tool_registry.get = MagicMock(return_value=mock_tool)

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "read it"}]):
        events.append(evt)

    states = [e.state for e in events]
    assert AgentState.DONE in states
    tool_msgs = _tool_messages(agent.llm_client)
    assert len(tool_msgs) == 1
    ctx_content = tool_msgs[0]["content"]
    assert "工具结果已缩减" in ctx_content
    assert "spill://" in ctx_content
    assert len(ctx_content) < 600

    # UI 事件保留全文 (工具结果经 json.dumps 序列化后下发)
    observing = next(e for e in events if e.state == AgentState.OBSERVING)
    assert json.loads(observing.tool_result.content) == big_text


@pytest.mark.asyncio()
async def test_run_loop_run_budget_exhaustion_stops_injecting_results(monkeypatch, tmp_path):
    """run 级累计预算耗尽后, 后续工具结果不再注入上下文, 以占位说明替代。

    预算 10 字符: 第一个结果 (json 后 ~52 字符) 只注入前 10 字符并耗尽
    预算; 第二个结果 allowed=0 → 整条替换为"未注入上下文"占位说明。
    """
    monkeypatch.setenv("SAGE_TOOL_RESULT_CAP_CHARS", "10000")
    monkeypatch.setenv("SAGE_TOOL_RESULT_RUN_BUDGET_CHARS", "10")
    monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))

    def _tool(name: str, body: str) -> LLMToolCall:
        return LLMToolCall(id=f"call_{name}", name=name, arguments="{}")

    call_a = _tool("a", "")
    call_b = _tool("b", "")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[
            _make_response(content="", tool_calls=[call_a]),
            _make_response(content="", tool_calls=[call_b]),
            _make_response(content="done"),
        ]
    )

    def _make_tool_registry(_: str):
        mock_tool = MagicMock()
        mock_tool.execute = MagicMock(
            return_value=MagicMock(success=True, content="y" * 50, error=None)
        )
        return mock_tool

    agent.tool_registry.get = MagicMock(side_effect=_make_tool_registry)

    events = []
    async for evt in agent.run_loop([{"role": "user", "content": "go"}]):
        events.append(evt)

    states = [e.state for e in events]
    assert AgentState.DONE in states

    tool_msgs = [m for m in agent.llm_client.chat.call_args_list[2].args[0]
                 if m.get("role") == "tool"]
    assert len(tool_msgs) == 2
    # 第一个: 部分注入 (预算 10 字符) + 截断说明; 第二个: 预算耗尽 → 全占位
    assert "工具结果已缩减" in tool_msgs[0]["content"]
    assert "未注入上下文" in tool_msgs[1]["content"]


# ============================================================================
# RT2 (round7): 上下文溢出急救压缩 + 重试闭环
# ============================================================================


def _overflow_error() -> LLMError:
    return LLMError(LLMErrorType.CONTEXT_OVERFLOW, "This model's maximum context length is exceeded")


def _long_history() -> list:
    """system + 6 组 assistant(tool_calls)/tool + user —— 长到压缩有实感。"""
    messages = [{"role": "system", "content": "system prompt"}]
    for i in range(6):
        messages.append(
            {
                "role": "assistant",
                "content": "x" * 2000,
                "tool_calls": [
                    {"id": f"call_{i}", "type": "function", "function": {"name": "t", "arguments": "{}"}}
                ],
            }
        )
        messages.append({"role": "tool", "tool_call_id": f"call_{i}", "content": "y" * 5000})
    messages.append({"role": "user", "content": "继续"})
    return messages


@pytest.mark.asyncio()
async def test_overflow_first_aid_compacts_and_retries(monkeypatch):
    """首次 LLM 调用抛 CONTEXT_OVERFLOW → 就地压缩后重试一次 → DONE。

    不变式：消息条数/顺序/role/tool_call_id 不变；早期 tool 结果被截断
    并带标记；重试后正常完成。
    """
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    agent = SageAgent()
    agent._reset_read_dedup = MagicMock()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[_overflow_error(), _make_response(content="完成")]
    )

    messages = _long_history()
    roles_before = [m["role"] for m in messages]

    events = []
    async for evt in agent.run_loop(messages):
        events.append(evt)

    assert AgentState.DONE in [e.state for e in events]
    assert agent.llm_client.chat.await_count == 2
    # P1-12: run 起点 + 急救压缩后都要重置（stub 不得指向被截断的旧结果）
    assert agent._reset_read_dedup.call_count >= 2
    # 结构不变式：原有 N 条的结构不动（DONE 后 run_loop 会追加 1 条 assistant）
    assert [m["role"] for m in messages[: len(roles_before)]] == roles_before
    assert len(messages) == len(roles_before) + 1
    assert messages[-1]["role"] == "assistant"
    early_tool = messages[2]
    assert early_tool["content"].endswith("[已压缩：早期工具结果]")
    assert early_tool["tool_call_id"] == "call_0"


@pytest.mark.asyncio()
async def test_overflow_persists_after_max_first_aid_attempts(monkeypatch):
    """始终溢出 → 三次急救（阶梯 6/2/1）+ 一次溢出恢复耗尽后按原错误面抛出。"""
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    agent = SageAgent()
    agent._reset_read_dedup = MagicMock()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(side_effect=_overflow_error())

    messages = _long_history()
    async def _consume() -> None:
        async for _ in agent.run_loop(messages):
            pass

    with pytest.raises(LLMError) as exc_info:
        await _consume()
    assert exc_info.value.type == LLMErrorType.CONTEXT_OVERFLOW
    # 初始 1 次 + 3 次急救重试 + 1 次溢出恢复 = 5 次调用
    assert agent.llm_client.chat.await_count == 5
    # P1-12: run 起点 + 3 次急救 + 1 次溢出恢复，每处改写历史后都重置去重。
    assert agent._reset_read_dedup.call_count >= 4


@pytest.mark.asyncio()
async def test_overflow_same_payload_not_retried(monkeypatch):
    """急救没能改变 payload（短消息无可截断）→ 不再盲目重试同一字节。"""
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    agent = SageAgent()
    agent._reset_read_dedup = MagicMock()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(side_effect=_overflow_error())

    messages = [{"role": "user", "content": "hi"}]

    async def _consume() -> None:
        async for _ in agent.run_loop(messages):
            pass

    with pytest.raises(LLMError) as exc_info:
        await _consume()
    assert exc_info.value.type == LLMErrorType.CONTEXT_OVERFLOW
    # 首次失败后急救无改动 → digest 相同 → 只调用一次
    assert agent.llm_client.chat.await_count == 1


@pytest.mark.asyncio()
async def test_overflow_strips_media_before_first_aid(monkeypatch):
    """P2-A: 含图请求溢出 → 先剥离媒体（保留文本）后重试成功。"""
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    agent = SageAgent()
    agent._reset_read_dedup = MagicMock()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=[_overflow_error(), _make_response(content="完成")]
    )

    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "看图"},
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,AAA"},
                },
            ],
        }
    ]

    events = []
    async for evt in agent.run_loop(messages):
        events.append(evt)

    assert AgentState.DONE in [e.state for e in events]
    assert agent.llm_client.chat.await_count == 2
    second_messages = agent.llm_client.chat.call_args_list[1].args[0]
    content = second_messages[0]["content"]
    assert all(
        not (isinstance(p, dict) and p.get("type") == "image_url")
        for p in content
    )
    assert any(
        isinstance(p, dict) and p.get("type") == "text" for p in content
    )


def test_cache_likely_warm_uses_cache_clock_evidence(monkeypatch):
    """P2-B: 温热由缓存证据驱动（assumed 暖 / cold 冷 / 无证据冷）。"""
    agent = SageAgent()
    monkeypatch.delenv("SAGE_PROMPT_CACHE_TTL_SECONDS", raising=False)
    assert agent._cache_likely_warm() is False
    # 无命中证据、TTL 内 → assumed 暖（P2-A 旧语义）
    agent._cache_clock.observe({"prompt_tokens": 2000, "cached_tokens": 0})
    assert agent._cache_likely_warm() is True
    # 曾命中后最近一次未命中 → cold
    agent._cache_clock.observe({"prompt_tokens": 2000, "cached_tokens": 1500})
    agent._cache_clock.observe({"prompt_tokens": 2000, "cached_tokens": 0})
    assert agent._cache_likely_warm() is False


@pytest.mark.asyncio()
async def test_overflow_mid_stream_skips_first_aid(monkeypatch):
    """首个增量之后失败（无法安全重放）→ 不急救重试，按原错误面抛出。"""
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    agent = SageAgent()
    agent.llm_client = MagicMock()
    # _should_stream 读 stream_unsupported（MagicMock 自动属性为真值会被判为
    # "已禁用流式"）——显式置 False 才会走 chat_stream_events 流式路径。
    agent.llm_client.stream_unsupported = False

    async def _stream_gen(*args, **kwargs):
        yield ("content_delta", "partial ")
        raise _overflow_error()

    agent.llm_client.chat_stream_events = _stream_gen
    agent.llm_client.chat = AsyncMock(return_value=_make_response(content="should not happen"))

    messages = [{"role": "user", "content": "hi"}]
    async def _consume() -> None:
        async for _ in agent.run_loop(messages):
            pass

    with pytest.raises(LLMError) as exc_info:
        await _consume()
    assert exc_info.value.type == LLMErrorType.CONTEXT_OVERFLOW
    assert getattr(exc_info.value, "_saw_content_delta", False) is True
    agent.llm_client.chat.assert_not_awaited()


@pytest.mark.asyncio()
async def test_high_water_proactive_compaction(monkeypatch):
    """迭代边界高水位预防：估算超预算 → 先压缩再调 LLM（无溢出也生效）。

    不变式：迭代边界只做**保结构**压缩 —— 不删消息，条数/顺序/role 不变
        （run_loop 只追加本轮 assistant 回复）；早期 tool 结果被截断并留标记。
    """
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", "1")  # 阈值压到极小触发压缩
    # 本用例锁定"保结构"契约，显式关闭最终准入（P1-8-lite 会删消息）。
    monkeypatch.setenv("SAGE_COMPACT_FINAL_ADMISSION", "0")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    chat = AsyncMock(return_value=_make_response(content="ok"))
    agent.llm_client.chat = chat

    messages = _long_history()
    original_roles = [m.get("role") for m in messages]
    original_len = len(messages)
    events = []
    async for evt in agent.run_loop(messages):
        events.append(evt)

    assert AgentState.DONE in [e.state for e in events]
    assert chat.await_count == 1
    # 保结构压缩：不删消息，只追加本轮 assistant 回复
    assert len(messages) == original_len + 1
    assert [m.get("role") for m in messages[:original_len]] == original_roles
    # 早期 tool 结果被截断并留下标记
    early_tool = next(m for m in messages if m.get("tool_call_id") == "call_0")
    assert early_tool["content"].endswith("[已压缩：早期工具结果]")
    has_compression_marker = any(
        "[已压缩" in str(m.get("content", ""))
        for m in messages
        if isinstance(m, dict)
    )
    assert has_compression_marker


@pytest.mark.asyncio()
async def test_non_overflow_llm_error_not_first_aided(monkeypatch):
    """非溢出 LLMError（如 rate_limited）不触发急救压缩，直接透传。"""
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(
        side_effect=LLMError(LLMErrorType.RATE_LIMITED, "rate limited", retry_after=1)
    )

    messages = _long_history()
    snapshot = [dict(m) for m in messages]
    async def _consume() -> None:
        async for _ in agent.run_loop(messages):
            pass

    with pytest.raises(LLMError) as exc_info:
        await _consume()
    assert exc_info.value.type == LLMErrorType.RATE_LIMITED
    assert agent.llm_client.chat.await_count == 1
    assert messages == snapshot


# ---- 迭代边界级联压缩（micro → first_aid）与熔断 ------------------------------


def _paired_history(pairs: int, tool_name: str, tool_chars: int = 5000) -> list:
    """构造 run_loop 真实形态的历史：tool 消息不带 name，靠 id 反查。"""
    messages = [{"role": "system", "content": "system prompt"}]
    for i in range(pairs):
        messages.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": f"call_{i}",
                        "type": "function",
                        "function": {"name": tool_name, "arguments": "{}"},
                    }
                ],
            }
        )
        messages.append(
            {"role": "tool", "tool_call_id": f"call_{i}", "content": "y" * tool_chars}
        )
    messages.append({"role": "user", "content": "继续"})
    return messages


@pytest.mark.asyncio()
async def test_microcompact_runs_before_first_aid(monkeypatch):
    """超预算时优先 micro：白名单工具旧结果被清成哨兵串，而非截断标记。"""
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", "1")
    monkeypatch.setenv("SAGE_COMPACT_FINAL_ADMISSION", "0")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(return_value=_make_response(content="ok"))

    messages = _paired_history(6, "read_file")
    async for _ in agent.run_loop(messages):
        pass

    early_tool = next(m for m in messages if m.get("tool_call_id") == "call_0")
    assert early_tool["content"] == "[旧工具结果已清除]"


@pytest.mark.asyncio()
async def test_non_whitelisted_tool_falls_through_to_first_aid(monkeypatch):
    """白名单外工具 micro 不动手，级联降级到 first_aid 的截断标记。"""
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", "1")
    monkeypatch.setenv("SAGE_COMPACT_FINAL_ADMISSION", "0")
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(return_value=_make_response(content="ok"))

    messages = _paired_history(6, "office_read")
    async for _ in agent.run_loop(messages):
        pass

    early_tool = next(m for m in messages if m.get("tool_call_id") == "call_0")
    assert early_tool["content"].endswith("[已压缩：早期工具结果]")


@pytest.mark.asyncio()
async def test_compaction_uses_model_context_window(monkeypatch):
    """预算按 llm_config.context_window 派生，不是固定 100k 常量。"""
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    agent = SageAgent()
    agent.llm_config = MagicMock()
    # 窗口小到必然触发，窗口大到不该触发——同一个 agent 只靠窗口参数区分。
    agent.llm_config.context_window = 20_000
    agent.llm_config.max_tokens = 4_000
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(return_value=_make_response(content="ok"))

    # 条数要够多，早期条目才落在 first_aid 的保留区之外。
    small_window = _paired_history(8, "read_file", tool_chars=5_000)
    before = [dict(m) for m in small_window]
    async for _ in agent.run_loop(small_window):
        pass
    assert small_window != before, "小窗口应触发压缩"

    agent.llm_config.context_window = 2_000_000
    big_window = _paired_history(8, "read_file", tool_chars=5_000)
    tool_before = [m["content"] for m in big_window if m.get("role") == "tool"]
    async for _ in agent.run_loop(big_window):
        pass
    # run_loop 自己会追加本轮 assistant 回复，只比对工具结果本身。
    assert [m["content"] for m in big_window if m.get("role") == "tool"] == tool_before, (
        "大窗口不应触发压缩"
    )


def test_compact_if_over_budget_circuit_breaks(monkeypatch):
    """压不下时累计失败，达阈值后停止继续尝试。"""
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", "1")
    agent = SageAgent()
    agent.llm_config = MagicMock()
    agent.llm_config.context_window = None
    agent.llm_config.max_tokens = 4096

    # 全是 system 消息——两级压缩都不动它，必然压不下。
    messages = [{"role": "system", "content": "s" * 50_000} for _ in range(4)]

    failures = 0
    for iteration in range(6):
        snapshot = [dict(m) for m in messages]
        failures = agent._compact_if_over_budget(messages, iteration, failures)
        if iteration >= 3:
            assert messages == snapshot, f"第 {iteration} 次已熔断，不应再改写"
    assert failures >= 3


def test_compact_if_over_budget_resets_on_success(monkeypatch):
    """压到预算内即清零失败计数（预算必须可达——1 永远压不下）。"""
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", "10000")
    agent = SageAgent()
    # v7：预算按"历史 + 工具 schema"共享；置空工具集让 10k 预算只衡量历史，
    # 否则默认工具集 schema 开销会吃掉整个预算、压到 6.3k 后仍判超限。
    agent.get_available_tools = MagicMock(return_value=[])
    agent.llm_config = MagicMock()
    agent.llm_config.context_window = None
    agent.llm_config.max_tokens = 4096

    # 20 组结果压缩后只剩最近 5 条（约 6.3k token），低于 10k 预算。
    messages = _paired_history(20, "read_file", tool_chars=5_000)
    assert agent._compact_if_over_budget(messages, 0, 2) == 0


# ── P1-9 defer-to-real-usage + P1-8-lite 最终准入 ──────────────────────


def _small_messages(count: int, chars: int = 295) -> list:
    """构造大量小消息（单条低于 first_aid 的截断阈值：tool 400 / prose 800）。"""
    return [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"m{i} " + "x" * chars,
        }
        for i in range(count)
    ]


def _budget_agent(monkeypatch, budget: str = "10000") -> SageAgent:
    monkeypatch.setenv("SAGE_RUN_CTX_BUDGET_TOKENS", budget)
    agent = SageAgent()
    agent.get_available_tools = MagicMock(return_value=[])
    agent.llm_config = MagicMock()
    agent.llm_config.context_window = None
    agent.llm_config.max_tokens = 4096
    return agent


def test_compact_defers_when_estimate_only_soft_overage(monkeypatch):
    """P1-9: 无 provider 证据且仅软超限（≤1.25x）→ 不压缩，等真实 usage。"""
    agent = _budget_agent(monkeypatch)
    messages = _small_messages(130)  # ≈ 11.3k tok vs 10k 预算（1.13x）
    snapshot = [dict(m) for m in messages]
    assert agent._compact_if_over_budget(messages, 0, 0) == 0
    assert messages == snapshot


def test_compact_runs_when_estimate_only_hard_overage(monkeypatch):
    """P1-9: 硬超限（>1.25x）仍立即压缩；P1-8-lite 最终准入 shadow 最旧消息。"""
    agent = _budget_agent(monkeypatch)
    messages = _small_messages(280)  # ≈ 24k tok，远超预算
    assert agent._compact_if_over_budget(messages, 0, 0) == 0
    assert len(messages) < 280
    assert any(
        "上下文溢出恢复" in str(m.get("content", "")) for m in messages
    )


def test_compact_uses_provider_evidence_even_soft_overage(monkeypatch):
    """P1-9: 有 provider 实报时即使软超限也压缩（证据优先于本地估算）。"""
    agent = _budget_agent(monkeypatch)
    messages = _small_messages(130)
    failures = agent._compact_if_over_budget(
        messages, 0, 0, provider_prompt_tokens=12_000
    )
    assert failures == 0
    assert len(messages) < 130


def test_final_admission_can_be_disabled(monkeypatch):
    """P1-8-lite: SAGE_COMPACT_FINAL_ADMISSION=0 保持保结构契约（不删消息）。"""
    agent = _budget_agent(monkeypatch)
    monkeypatch.setenv("SAGE_COMPACT_FINAL_ADMISSION", "0")
    messages = _small_messages(280)
    assert agent._compact_if_over_budget(messages, 0, 0) == 1
    assert len(messages) == 280


def test_defer_ceiling_respects_physical_window(monkeypatch):
    """P1-9: 软阈值受 window - max_tokens 封顶，避免发出超物理窗口请求。"""
    agent = _budget_agent(monkeypatch)
    agent.llm_config.context_window = 12_000
    agent.llm_config.max_tokens = 4_000
    messages = _small_messages(130)  # ≈11.3k > window-output(8k)，物理上超限
    failures = agent._compact_if_over_budget(messages, 0, 0)
    assert failures == 0
    assert len(messages) < 130  # 未被延后，走压缩/准入


def test_final_admission_skips_within_estimate_tolerance(monkeypatch):
    """P1-8-lite: 仅超预算 5% 以内不触发删除（估算误差内）。"""
    agent = _budget_agent(monkeypatch)
    messages = _small_messages(116)  # ≈10.1k，1.01x
    failures = agent._compact_if_over_budget(
        messages, 0, 0, provider_prompt_tokens=11_000
    )
    assert failures == 1
    assert len(messages) == 116


def test_final_admission_records_single_compaction_event(monkeypatch):
    """P1-8-lite: 一个回合只写一条合并事件（含 final_admission 层）。"""
    agent = _budget_agent(monkeypatch)
    agent._current_session_id = "sess-test"
    import backend.chat.context_pipeline as cp

    captured = []
    monkeypatch.setattr(
        cp,
        "safe_record_compaction_event",
        lambda ev: captured.append(ev) or True,
    )
    messages = _small_messages(280)
    assert agent._compact_if_over_budget(messages, 0, 0) == 0
    assert len(captured) == 1
    ev = captured[0]
    assert ev.kind is cp.CompactionEventKind.MECHANICAL
    assert ev.trigger is cp.CompactionTrigger.TURN_THRESHOLD
    assert ev.outcome is cp.CompactionOutcome.COMMITTED
    assert "final_admission" in ev.layers_applied
    assert ev.layer_savings.get("final_admission", 0) > 0
    assert ev.tokens_after < ev.tokens_before


def test_final_admission_preserves_system_and_tool_pairing(monkeypatch):
    """P1-8-lite 默认开启时：系统提示保留、tool_call↔tool 配对不破裂。"""
    agent = _budget_agent(monkeypatch, budget="2000")
    agent._current_session_id = "sess-pair"
    messages = _paired_history(80, "office_read", tool_chars=100)
    failures = agent._compact_if_over_budget(messages, 0, 0)
    assert failures == 0
    assert messages[0]["role"] == "system"
    pending = set()
    for msg in messages:
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            pending = {call["id"] for call in msg["tool_calls"]}
        elif msg.get("role") == "tool":
            assert msg.get("tool_call_id") in pending


# ── P1-12 read_file 去重重置 ─────────────────────────────


def test_compaction_resets_read_dedup(monkeypatch):
    """P1-12: 压缩生效后必须清空 read_file 去重状态。"""
    agent = _budget_agent(monkeypatch)
    tool = MagicMock()
    agent.tool_registry = MagicMock()
    agent.tool_registry.get = MagicMock(return_value=tool)
    messages = _small_messages(280)
    assert agent._compact_if_over_budget(messages, 0, 0) == 0
    tool.reset_read_dedup.assert_called_once()


def test_reset_read_dedup_noop_without_registry():
    """P1-12: 无注册表/无 read_file 工具时重置操作不抛错。"""
    agent = SageAgent()
    agent.tool_registry = None
    agent._reset_read_dedup()


@pytest.mark.asyncio()
async def test_run_loop_resets_read_dedup_at_start(monkeypatch):
    """P1-12: 每个 run 起点都清空去重状态；未压缩时不额外重置。"""
    monkeypatch.delenv("SAGE_RUN_CTX_BUDGET_TOKENS", raising=False)
    agent = SageAgent()
    agent._reset_read_dedup = MagicMock()
    agent.get_available_tools = MagicMock(return_value=[])
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(return_value=_make_response(content="ok"))

    async for _ in agent.run_loop([{"role": "user", "content": "hi"}]):
        pass

    agent._reset_read_dedup.assert_called_once()


# ==================== P2-K: 完成闸门（todo 未完成收尾提醒） ====================


def _gate_agent_side_effect(responses):
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(side_effect=responses)
    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(
        return_value=MagicMock(success=True, content={}, error=None)
    )
    agent.tool_registry.get = MagicMock(return_value=mock_tool)
    return agent


def _seed_open_todos(session_id: str, status: str = "pending") -> None:
    from backend.tools import todo_state

    todo_state.get_todo_store().replace(
        session_id, [{"content": "未完成项", "status": status}]
    )


@pytest.mark.asyncio()
async def test_run_loop_todo_gate_nudges_once_on_open_todos():
    """用过 todo_write + 有未完成项 → 最终答案后注入一次提醒并继续。"""
    session = "p2k-gate-1"
    _seed_open_todos(session)
    todo_call = LLMToolCall(id="t1", name="todo_write", arguments='{"todos": []}')
    agent = _gate_agent_side_effect(
        [
            _make_response(content="", tool_calls=[todo_call]),
            _make_response(content="草稿答案"),
            _make_response(content="最终答案"),
        ]
    )

    events = []
    async for evt in agent.run_loop(
        [{"role": "user", "content": "做任务"}], session_id=session
    ):
        events.append(evt)

    assert agent.llm_client.chat.await_count == 3
    done_evt = next(e for e in events if e.state == AgentState.DONE)
    assert done_evt.content == "最终答案"


@pytest.mark.asyncio()
async def test_run_loop_no_todo_gate_without_todo_write():
    """没调用过 todo_write 的纯问答回合不触发闸门。"""
    session = "p2k-gate-2"
    _seed_open_todos(session)
    agent = _gate_agent_side_effect([_make_response(content="答案是 42")])

    events = []
    async for evt in agent.run_loop(
        [{"role": "user", "content": "问题"}], session_id=session
    ):
        events.append(evt)

    assert agent.llm_client.chat.await_count == 1
    done_evt = next(e for e in events if e.state == AgentState.DONE)
    assert done_evt.content == "答案是 42"


@pytest.mark.asyncio()
async def test_run_loop_no_todo_gate_when_all_completed():
    """todo 全部 completed 时收尾不触发提醒。"""
    session = "p2k-gate-3"
    _seed_open_todos(session, status="completed")
    todo_call = LLMToolCall(id="t1", name="todo_write", arguments='{"todos": []}')
    agent = _gate_agent_side_effect(
        [
            _make_response(content="", tool_calls=[todo_call]),
            _make_response(content="完成"),
        ]
    )

    async for _ in agent.run_loop(
        [{"role": "user", "content": "x"}], session_id=session
    ):
        pass

    assert agent.llm_client.chat.await_count == 2


@pytest.mark.asyncio()
async def test_run_loop_todo_gate_env_off(monkeypatch):
    """SAGE_TODO_GATE=0 时闸门关闭（行为回退到无闸门）。"""
    monkeypatch.setenv("SAGE_TODO_GATE", "0")
    session = "p2k-gate-4"
    _seed_open_todos(session)
    todo_call = LLMToolCall(id="t1", name="todo_write", arguments='{"todos": []}')
    agent = _gate_agent_side_effect(
        [
            _make_response(content="", tool_calls=[todo_call]),
            _make_response(content="收尾"),
        ]
    )

    async for _ in agent.run_loop(
        [{"role": "user", "content": "x"}], session_id=session
    ):
        pass

    assert agent.llm_client.chat.await_count == 2


# ==================== P2: 可选 tool-less 完成 verifier 闸门 ====================


@pytest.mark.asyncio()
async def test_run_loop_completion_verifier_nudges_once_when_enabled(monkeypatch):
    """SAGE_COMPLETION_VERIFIER=1 + verifier 否决 → 注入一次提醒继续，随后正常收尾。"""
    monkeypatch.setenv("SAGE_COMPLETION_VERIFIER", "1")
    agent = _gate_agent_side_effect(
        [
            _make_response(content="草稿答案"),
            _make_response(content="最终答案"),
        ]
    )
    messages = [{"role": "user", "content": "修好登录 bug"}]
    reminder_mock = AsyncMock(side_effect=["verifier-reminder", None])
    with patch(
        "backend.chat.completion_verifier.build_completion_verifier_reminder",
        new=reminder_mock,
    ):
        events = []
        async for evt in agent.run_loop(messages):
            events.append(evt)

    assert agent.llm_client.chat.await_count == 2
    assert reminder_mock.await_count == 1
    assert any(
        m.get("role") == "system" and m.get("content") == "verifier-reminder"
        for m in messages
    )
    done_evt = next(e for e in events if e.state == AgentState.DONE)
    assert done_evt.content == "最终答案"


@pytest.mark.asyncio()
async def test_run_loop_completion_verifier_default_off_skips_verifier(monkeypatch):
    """默认关：env 未设置时 verifier 不被调用，单轮直接 DONE。"""
    monkeypatch.delenv("SAGE_COMPLETION_VERIFIER", raising=False)
    agent = _gate_agent_side_effect([_make_response(content="答案是 42")])
    verify_mock = AsyncMock(side_effect=AssertionError("verifier 不应被调用"))
    with patch(
        "backend.chat.completion_verifier.verify_completion", new=verify_mock
    ):
        async for _ in agent.run_loop(
            [{"role": "user", "content": "问题"}]
        ):
            pass

    assert agent.llm_client.chat.await_count == 1
    assert verify_mock.await_count == 0


@pytest.mark.asyncio()
async def test_run_loop_completion_verifier_error_fails_open(monkeypatch):
    """闸门异常不打断主循环（异常放行，仍正常 DONE）。"""
    monkeypatch.setenv("SAGE_COMPLETION_VERIFIER", "1")
    agent = _gate_agent_side_effect([_make_response(content="答案")])
    with patch(
        "backend.chat.completion_verifier.build_completion_verifier_reminder",
        new=AsyncMock(side_effect=RuntimeError("boom")),
    ):
        events = []
        async for evt in agent.run_loop([{"role": "user", "content": "问题"}]):
            events.append(evt)

    assert agent.llm_client.chat.await_count == 1
    done_evt = next(e for e in events if e.state == AgentState.DONE)
    assert done_evt.content == "答案"

