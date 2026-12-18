"""多信号 runaway 守卫单测（2026-12-18）。

覆盖：
- 四类信号：abab_cycle / same_error / unchanged_result / unchanged_progress；
- 每类信号全 run 只触发一次（notified_signals）；
- 窗口滑动淘汰旧 digest；工具性进展清零无进展连击；
- M1：assistant 正文不打断无进展连击；L4：纯正文步（空响应重试）不计数；
- L1：unchanged_result 排除错误 digest；L2：无冒号签名截断；
- env 开关 SAGE_RUNAWAY_GUARD；
- StepRecord.result_digests 由 build_step_record 填充（含重复、跳过空白）；
- run_loop 集成：连续无进展步骤注入 system 软提醒（不硬阻断）且不破坏消息次序。
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.core.legacy.agent import SageAgent
from backend.core.legacy.agent_state import AgentState
from backend.core.legacy.iteration_budget import StepRecord, build_step_record
from backend.core.legacy.llm_client import LLMResponse, LLMToolCall
from backend.core.legacy.runaway_guard import (
    SIGNAL_ABAB,
    SIGNAL_SAME_ERROR,
    SIGNAL_UNCHANGED_PROGRESS,
    SIGNAL_UNCHANGED_RESULT,
    RunawayConfig,
    RunawayGuard,
)

pytestmark = pytest.mark.unit

_SIG_A = 'search_tool:{"q": "a"}'
_SIG_B = 'search_tool:{"q": "b"}'


def _step(
    *,
    signatures=(),
    result_digests=(),
    result_hashes=(),
    error_hashes=(),
    productive: bool = True,
) -> StepRecord:
    return StepRecord(
        index=0,
        signatures=tuple(signatures),
        result_digests=tuple(result_digests),
        result_hashes=tuple(result_hashes),
        error_hashes=tuple(error_hashes),
        productive=productive,
    )


# ---------------------------------------------------------------------------
# 信号判定
# ---------------------------------------------------------------------------


def test_abab_cycle_detected_and_notified_once():
    guard = RunawayGuard()
    step_a = _step(signatures=[_SIG_A], result_hashes=["n"])
    step_b = _step(signatures=[_SIG_B], result_hashes=["n"])
    assert guard.record_step(step_a) == ()
    assert guard.record_step(step_b) == ()
    assert guard.record_step(step_a) == ()

    verdicts = guard.record_step(step_b)
    assert [v.signal for v in verdicts] == [SIGNAL_ABAB]
    assert "交替" in verdicts[0].nudge
    assert "search_tool" in verdicts[0].detail
    assert SIGNAL_ABAB in guard.notified_signals

    # 同类信号全 run 只报一次
    assert guard.record_step(step_a) == ()
    assert guard.record_step(step_b) == ()


def test_abab_requires_two_distinct_signatures():
    guard = RunawayGuard()
    for _ in range(4):
        verdicts = guard.record_step(_step(signatures=[_SIG_A], result_hashes=["n"]))
        assert verdicts == ()
    assert SIGNAL_ABAB not in guard.notified_signals


def test_same_error_detected_on_repeat():
    guard = RunawayGuard()
    assert guard.record_step(_step(error_hashes=["e1"])) == ()
    verdicts = guard.record_step(_step(error_hashes=["e1"]))
    assert [v.signal for v in verdicts] == [SIGNAL_SAME_ERROR]
    assert "错误" in verdicts[0].nudge


def test_unchanged_result_needs_three_occurrences():
    guard = RunawayGuard()
    step = {"result_digests": ["r1"], "result_hashes": ["n"]}
    assert guard.record_step(_step(**step)) == ()
    assert guard.record_step(_step(**step)) == ()
    verdicts = guard.record_step(_step(**step))
    assert [v.signal for v in verdicts] == [SIGNAL_UNCHANGED_RESULT]
    assert "结果" in verdicts[0].nudge


def test_unchanged_result_within_single_step():
    """单步内多个并行工具返回同一结果 → 也计数（≥3 立即命中）。"""
    guard = RunawayGuard()
    verdicts = guard.record_step(_step(result_digests=["r1", "r1", "r1"]))
    assert [v.signal for v in verdicts] == [SIGNAL_UNCHANGED_RESULT]


def test_unchanged_result_ignores_error_digests():
    """L1：错误结果只触发 same_error，不随后再触发 unchanged_result。"""
    guard = RunawayGuard()
    step = _step(error_hashes=["e1"], result_digests=["e1"])
    guard.record_step(step)
    v2 = guard.record_step(step)
    assert [v.signal for v in v2] == [SIGNAL_SAME_ERROR]
    v3 = guard.record_step(step)
    assert SIGNAL_UNCHANGED_RESULT not in [v.signal for v in v3]
    assert SIGNAL_UNCHANGED_RESULT not in guard.notified_signals


def test_unchanged_progress_after_three_unproductive_steps():
    guard = RunawayGuard()
    unp = {"signatures": ["noop:{}"]}
    assert guard.record_step(_step(**unp)) == ()
    assert guard.record_step(_step(**unp)) == ()
    verdicts = guard.record_step(_step(**unp))
    assert [v.signal for v in verdicts] == [SIGNAL_UNCHANGED_PROGRESS]
    assert "进展" in verdicts[0].nudge


def test_unchanged_progress_ignores_assistant_content():
    """M1：assistant 正文（productive=True）不打断无进展连击。"""
    guard = RunawayGuard()
    step = {"signatures": ["noop:{}"], "productive": True}
    guard.record_step(_step(**step))
    guard.record_step(_step(**step))
    verdicts = guard.record_step(_step(**step))
    assert [v.signal for v in verdicts] == [SIGNAL_UNCHANGED_PROGRESS]


def test_pure_content_step_ignored_in_streak():
    """L4：纯正文步（无工具活动，如空响应重试）不计入无进展连击。"""
    guard = RunawayGuard()
    guard.record_step(_step(signatures=["noop:{}"]))
    guard.record_step(_step(signatures=["noop:{}"]))
    assert guard.record_step(_step(productive=True)) == ()
    assert guard.record_step(_step(productive=True)) == ()
    verdicts = guard.record_step(_step(signatures=["noop:{}"]))
    assert [v.signal for v in verdicts] == [SIGNAL_UNCHANGED_PROGRESS]


def test_productive_tool_step_resets_unproductive_streak():
    guard = RunawayGuard()
    unp = {"signatures": ["noop:{}"]}
    guard.record_step(_step(**unp))
    guard.record_step(_step(**unp))
    guard.record_step(_step(**unp, result_hashes=["new"]))
    guard.record_step(_step(**unp))
    guard.record_step(_step(**unp))
    verdicts = guard.record_step(_step(**unp, result_hashes=["new2"]))
    assert verdicts == ()
    assert SIGNAL_UNCHANGED_PROGRESS not in guard.notified_signals


def test_window_evicts_old_duplicates():
    """窗口滑动后旧重复 digest 被淘汰 —— 长间隔的同结果不算 runaway。"""
    guard = RunawayGuard(RunawayConfig(window=4, unchanged_result_limit=3))
    fired: list = []
    fired.extend(guard.record_step(_step(result_digests=["r1"], result_hashes=["n"])))
    fired.extend(guard.record_step(_step(result_digests=["r1"], result_hashes=["n"])))
    # 中间夹入别的结果 → 窗口内 r1 只剩 1 次
    fired.extend(
        guard.record_step(_step(result_digests=["x", "y"], result_hashes=["n"]))
    )
    fired.extend(guard.record_step(_step(result_digests=["z"], result_hashes=["n"])))
    fired.extend(guard.record_step(_step(result_digests=["r1"], result_hashes=["n"])))
    assert fired == []
    assert SIGNAL_UNCHANGED_RESULT not in guard.notified_signals


def test_same_error_window_eviction():
    guard = RunawayGuard(RunawayConfig(window=4, same_error_limit=2))
    fired: list = []
    for code in ("e1", "x", "y", "z", "w", "e1"):
        fired.extend(
            guard.record_step(_step(error_hashes=[code], result_hashes=["n"]))
        )
    assert fired == []
    assert SIGNAL_SAME_ERROR not in guard.notified_signals


def test_window_clamped_to_four():
    guard = RunawayGuard(RunawayConfig(window=1))
    step_a = _step(signatures=[_SIG_A], result_hashes=["n"])
    step_b = _step(signatures=[_SIG_B], result_hashes=["n"])
    guard.record_step(step_a)
    guard.record_step(step_b)
    guard.record_step(step_a)
    verdicts = guard.record_step(step_b)
    assert [v.signal for v in verdicts] == [SIGNAL_ABAB]


def test_abab_without_colon_signature_truncates_detail():
    """L2：无冒号超长签名截断，不把参数原样写进提醒。"""
    guard = RunawayGuard()
    sig_long = "weird_tool_without_colon_" + "x" * 80
    sig_b = "another"
    guard.record_step(_step(signatures=[sig_long], result_hashes=["n"]))
    guard.record_step(_step(signatures=[sig_b], result_hashes=["n"]))
    guard.record_step(_step(signatures=[sig_long], result_hashes=["n"]))
    verdicts = guard.record_step(_step(signatures=[sig_b], result_hashes=["n"]))
    assert [v.signal for v in verdicts] == [SIGNAL_ABAB]
    assert "…" in verdicts[0].detail
    assert len(verdicts[0].nudge) <= 300


def test_guard_disabled_returns_nothing(monkeypatch):
    guard = RunawayGuard(RunawayConfig(enabled=False))
    for _ in range(4):
        assert guard.record_step(_step(signatures=["noop:{}"])) == ()
    assert guard.notified_signals == frozenset()

    monkeypatch.setenv("SAGE_RUNAWAY_GUARD", "0")
    assert RunawayGuard.from_env().config.enabled is False
    monkeypatch.setenv("SAGE_RUNAWAY_GUARD", "yes")
    assert RunawayGuard.from_env().config.enabled is True
    monkeypatch.delenv("SAGE_RUNAWAY_GUARD", raising=False)
    assert RunawayGuard.from_env().config.enabled is True


def _verdicts_for(signal: str) -> list:
    guard = RunawayGuard()
    if signal == SIGNAL_ABAB:
        step_a = _step(signatures=[_SIG_A], result_hashes=["n"])
        step_b = _step(signatures=[_SIG_B], result_hashes=["n"])
        guard.record_step(step_a)
        guard.record_step(step_b)
        guard.record_step(step_a)
        return list(guard.record_step(step_b))
    if signal == SIGNAL_SAME_ERROR:
        guard.record_step(_step(error_hashes=["e1"]))
        return list(guard.record_step(_step(error_hashes=["e1"])))
    if signal == SIGNAL_UNCHANGED_RESULT:
        step = {"result_digests": ["r1"], "result_hashes": ["n"]}
        guard.record_step(_step(**step))
        guard.record_step(_step(**step))
        return list(guard.record_step(_step(**step)))
    for _ in range(2):
        guard.record_step(_step(signatures=["noop:{}"]))
    return list(guard.record_step(_step(signatures=["noop:{}"])))


def test_all_nudges_within_length_budget():
    for signal in (
        SIGNAL_ABAB,
        SIGNAL_SAME_ERROR,
        SIGNAL_UNCHANGED_RESULT,
        SIGNAL_UNCHANGED_PROGRESS,
    ):
        verdicts = _verdicts_for(signal)
        assert [v.signal for v in verdicts] == [signal]
        nudge = verdicts[0].nudge
        assert len(nudge) <= 300
        assert verdicts[0].detail in nudge


# ---------------------------------------------------------------------------
# StepRecord.result_digests（iteration_budget 扩展）
# ---------------------------------------------------------------------------


def test_build_step_record_carries_all_result_digests():
    seen: set = set()
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "list_dir", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "same-result"},
        {"role": "tool", "tool_call_id": "c2", "content": "same-result"},
    ]
    record = build_step_record(0, messages, seen)
    # 全部非空结果 digest 均记录（含重复）
    assert len(record.result_digests) == 2
    assert record.result_digests[0] == record.result_digests[1]
    # 旧字段语义不变：重复 digest 不进 result_hashes（仅新 digest）
    assert len(record.result_hashes) == 1
    # 纯空白结果不计入 result_digests
    blank = build_step_record(
        1, [{"role": "tool", "tool_call_id": "c3", "content": "   "}], seen
    )
    assert blank.result_digests == ()


# ---------------------------------------------------------------------------
# run_loop 集成：多信号软提醒注入
# ---------------------------------------------------------------------------


def _tool_response(call_id: str = "call_1", expression: str = "1+1") -> LLMResponse:
    # 非空 content 模拟真实模型：发起工具调用的同时带一句说明文字
    # （评审 M1 —— assistant 正文不算进展）。
    return LLMResponse(
        content="先检查一下",
        tool_calls=[
            LLMToolCall(
                id=call_id,
                name="list_dir",
                arguments=json.dumps({"expression": expression}),
            )
        ],
    )


def _text_response(content: str) -> LLMResponse:
    return LLMResponse(content=content, tool_calls=[])


def _make_agent(side_effects) -> SageAgent:
    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = AsyncMock(side_effect=side_effects)
    mock_tool = MagicMock()
    mock_tool.execute = MagicMock(
        return_value=MagicMock(success=True, content={"result": 2}, error=None)
    )
    agent.tool_registry.get = MagicMock(return_value=mock_tool)
    return agent


async def _collect(agent, **kwargs):
    messages = [{"role": "user", "content": "hi"}]
    events = []
    async for evt in agent.run_loop(messages, **kwargs):
        events.append(evt)
    return events, messages


def _assert_openai_tool_message_order(messages) -> None:
    """每条 assistant(tool_calls) 之后必须紧跟对应 tool 结果（中间不得插 system）。"""
    i = 0
    while i < len(messages):
        msg = messages[i]
        if not isinstance(msg, dict):
            i += 1
            continue
        tcs = msg.get("tool_calls")
        if msg.get("role") == "assistant" and tcs:
            for k, tc in enumerate(tcs):
                follow = messages[i + 1 + k]
                assert follow.get("role") == "tool"
                assert follow.get("tool_call_id") == tc.get("id")
            i += 1 + len(tcs)
            continue
        i += 1


@pytest.mark.asyncio()
async def test_run_loop_injects_multi_signal_nudges(monkeypatch):
    """连续相同结果的工具调用 → 注入多信号 system 软提醒且正常收尾。"""
    monkeypatch.setenv("SAGE_RUNAWAY_GUARD", "1")
    monkeypatch.setenv("SAGE_TOOL_REPEAT_SOFT_LIMIT", "0")
    monkeypatch.setenv("SAGE_TOOL_REPEAT_HARD_LIMIT", "0")
    agent = _make_agent(
        [
            _tool_response("call_1"),
            _tool_response("call_2"),
            _tool_response("call_3"),
            _tool_response("call_4"),
            _text_response("完成"),
        ]
    )
    events, messages = await _collect(agent, max_iterations=10)

    assert AgentState.DONE in [e.state for e in events]
    system_texts = [
        m.get("content", "") for m in messages if m.get("role") == "system"
    ]
    assert any("相同的工具结果重复出现" in t for t in system_texts)
    assert any("没有产生新的信息或改动" in t for t in system_texts)
    # 软提醒不阻断：4 次工具调用都执行
    assert agent.tool_registry.get.return_value.execute.call_count == 4
    # 评审 L5：system 提醒不得插进 assistant(tool_calls) 与其 tool 结果之间
    _assert_openai_tool_message_order(messages)


@pytest.mark.asyncio()
async def test_run_loop_injects_abab_nudge(monkeypatch):
    """A/B 交替工具调用 → abab_cycle system 软提醒。"""
    monkeypatch.setenv("SAGE_RUNAWAY_GUARD", "1")
    monkeypatch.setenv("SAGE_TOOL_REPEAT_SOFT_LIMIT", "0")
    monkeypatch.setenv("SAGE_TOOL_REPEAT_HARD_LIMIT", "0")
    agent = _make_agent(
        [
            _tool_response("call_1", expression="1+1"),
            _tool_response("call_2", expression="2+2"),
            _tool_response("call_3", expression="1+1"),
            _tool_response("call_4", expression="2+2"),
            _text_response("完成"),
        ]
    )
    events, messages = await _collect(agent, max_iterations=10)

    assert AgentState.DONE in [e.state for e in events]
    system_texts = [
        m.get("content", "") for m in messages if m.get("role") == "system"
    ]
    assert any("交替循环（ABAB）" in t for t in system_texts)
    _assert_openai_tool_message_order(messages)


@pytest.mark.asyncio()
async def test_run_loop_guard_disabled_by_env(monkeypatch):
    monkeypatch.setenv("SAGE_RUNAWAY_GUARD", "0")
    monkeypatch.setenv("SAGE_TOOL_REPEAT_SOFT_LIMIT", "0")
    monkeypatch.setenv("SAGE_TOOL_REPEAT_HARD_LIMIT", "0")
    agent = _make_agent(
        [
            _tool_response("call_1"),
            _tool_response("call_2"),
            _tool_response("call_3"),
            _tool_response("call_4"),
            _text_response("完成"),
        ]
    )
    events, messages = await _collect(agent, max_iterations=10)

    assert AgentState.DONE in [e.state for e in events]
    system_texts = [
        m.get("content", "") for m in messages if m.get("role") == "system"
    ]
    assert not any("相同的工具结果重复出现" in t for t in system_texts)
    assert not any("没有产生新的信息或改动" in t for t in system_texts)
