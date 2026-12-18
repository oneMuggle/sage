"""多信号 runaway 守卫单测（2026-12-18）。

覆盖：
- 四类信号：abab_cycle / same_error / unchanged_result / unchanged_progress；
- 每类信号全 run 只触发一次（notified_signals）；
- 窗口滑动淘汰旧 digest；productive 步清零无进展连击；
- env 开关 SAGE_RUNAWAY_GUARD；
- StepRecord.result_digests 由 build_step_record 填充（含重复、跳过空白）；
- run_loop 集成：连续无进展步骤注入 system 软提醒（不硬阻断）。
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
    error_hashes=(),
    productive: bool = True,
) -> StepRecord:
    return StepRecord(
        index=0,
        signatures=tuple(signatures),
        result_digests=tuple(result_digests),
        error_hashes=tuple(error_hashes),
        productive=productive,
    )


# ---------------------------------------------------------------------------
# 信号判定
# ---------------------------------------------------------------------------


def test_abab_cycle_detected_and_notified_once():
    guard = RunawayGuard()
    assert guard.record_step(_step(signatures=[_SIG_A])) == ()
    assert guard.record_step(_step(signatures=[_SIG_B])) == ()
    assert guard.record_step(_step(signatures=[_SIG_A])) == ()

    verdicts = guard.record_step(_step(signatures=[_SIG_B]))
    assert [v.signal for v in verdicts] == [SIGNAL_ABAB]
    assert "交替" in verdicts[0].nudge
    assert "search_tool" in verdicts[0].detail
    assert SIGNAL_ABAB in guard.notified_signals

    # 同类信号全 run 只报一次
    assert guard.record_step(_step(signatures=[_SIG_A])) == ()
    assert guard.record_step(_step(signatures=[_SIG_B])) == ()


def test_abab_requires_two_distinct_signatures():
    guard = RunawayGuard()
    for _ in range(4):
        verdicts = guard.record_step(_step(signatures=[_SIG_A]))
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
    assert guard.record_step(_step(result_digests=["r1"])) == ()
    assert guard.record_step(_step(result_digests=["r1"])) == ()
    verdicts = guard.record_step(_step(result_digests=["r1"]))
    assert [v.signal for v in verdicts] == [SIGNAL_UNCHANGED_RESULT]
    assert "结果" in verdicts[0].nudge


def test_unchanged_progress_after_three_unproductive_steps():
    guard = RunawayGuard()
    assert guard.record_step(_step(productive=False)) == ()
    assert guard.record_step(_step(productive=False)) == ()
    verdicts = guard.record_step(_step(productive=False))
    assert [v.signal for v in verdicts] == [SIGNAL_UNCHANGED_PROGRESS]
    assert "进展" in verdicts[0].nudge


def test_productive_step_resets_unproductive_streak():
    guard = RunawayGuard()
    guard.record_step(_step(productive=False))
    guard.record_step(_step(productive=False))
    guard.record_step(_step(productive=True))
    guard.record_step(_step(productive=False))
    guard.record_step(_step(productive=False))
    verdicts = guard.record_step(_step(productive=True))
    assert verdicts == ()
    assert SIGNAL_UNCHANGED_PROGRESS not in guard.notified_signals


def test_window_evicts_old_duplicates():
    """窗口滑动后旧重复 digest 被淘汰 —— 长间隔的同结果不算 runaway。"""
    guard = RunawayGuard(RunawayConfig(window=4, unchanged_result_limit=3))
    fired: list = []
    fired.extend(guard.record_step(_step(result_digests=["r1"])))
    fired.extend(guard.record_step(_step(result_digests=["r1"])))
    # 中间夹入别的结果 → 窗口内 r1 只剩 1 次
    fired.extend(guard.record_step(_step(result_digests=["x", "y"])))
    fired.extend(guard.record_step(_step(result_digests=["z"])))
    fired.extend(guard.record_step(_step(result_digests=["r1"])))
    assert fired == []
    assert SIGNAL_UNCHANGED_RESULT not in guard.notified_signals


def test_guard_disabled_returns_nothing(monkeypatch):
    guard = RunawayGuard(RunawayConfig(enabled=False))
    for _ in range(4):
        assert guard.record_step(_step(productive=False)) == ()
    assert guard.notified_signals == frozenset()

    monkeypatch.setenv("SAGE_RUNAWAY_GUARD", "0")
    assert RunawayGuard.from_env().config.enabled is False
    monkeypatch.setenv("SAGE_RUNAWAY_GUARD", "yes")
    assert RunawayGuard.from_env().config.enabled is True
    monkeypatch.delenv("SAGE_RUNAWAY_GUARD", raising=False)
    assert RunawayGuard.from_env().config.enabled is True


def test_nudge_is_short_and_includes_detail():
    guard = RunawayGuard()
    guard.record_step(_step(error_hashes=["e1"]))
    verdicts = guard.record_step(_step(error_hashes=["e1"]))
    assert len(verdicts) == 1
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


def _tool_response(call_id: str = "call_1") -> LLMResponse:
    return LLMResponse(
        content="",
        tool_calls=[
            LLMToolCall(
                id=call_id,
                name="list_dir",
                arguments=json.dumps({"expression": "1+1"}),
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
