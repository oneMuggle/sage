"""P2-X：非阻塞定时提问（timed ask）单测。"""

from __future__ import annotations

import asyncio

import pytest

from backend.core.legacy.agent import SageAgent
from backend.services.question_gate import (
    LATE_ANSWER_TTL_S,
    QuestionAnswer,
    QuestionRequest,
    UserQuestionGate,
)
from backend.tools.ask_user_tool import (
    DEFAULT_TIMED_ASK_TIMEOUT_S,
    MAX_TIMED_ASK_TIMEOUT_S,
    MIN_TIMED_ASK_TIMEOUT_S,
    TIMED_OUT_RESULT_TEXT,
    AskUserQuestionTool,
    format_late_answer_message,
    render_answer_result,
    resolve_timed_timeout,
    validate_ask_user_args,
)

pytestmark = pytest.mark.unit

_OPTIONS = [
    {"label": "A", "description": "option A"},
    {"label": "B", "description": "option B"},
]


# ---------------------------------------------------------------------------
# ask_user_tool：schema 校验 / 渲染 / 格式化
# ---------------------------------------------------------------------------


def test_validate_ask_user_timed_params():
    base = {"question": "选哪个？", "options": _OPTIONS}
    assert validate_ask_user_args({**base, "timed": True}) is None
    assert validate_ask_user_args({**base, "timed": True, "timeout_secs": 30}) is None
    assert validate_ask_user_args({**base, "timed": False}) is None
    assert validate_ask_user_args({**base, "timed": "yes"}) is not None
    assert validate_ask_user_args({**base, "timeout_secs": True}) is not None
    assert validate_ask_user_args({**base, "timeout_secs": "30"}) is not None
    assert (
        validate_ask_user_args(
            {**base, "timed": True, "timeout_secs": MIN_TIMED_ASK_TIMEOUT_S - 1}
        )
        is not None
    )
    assert (
        validate_ask_user_args(
            {**base, "timed": True, "timeout_secs": MAX_TIMED_ASK_TIMEOUT_S + 1}
        )
        is not None
    )


def test_resolve_timed_timeout():
    assert resolve_timed_timeout({}) is None
    assert resolve_timed_timeout({"timed": False}) is None
    assert (
        resolve_timed_timeout({"timed": True}) == DEFAULT_TIMED_ASK_TIMEOUT_S
    )
    assert resolve_timed_timeout({"timed": True, "timeout_secs": 30}) == 30
    # 非法值回落默认（校验层已拦，二道防线）
    assert (
        resolve_timed_timeout({"timed": True, "timeout_secs": 1})
        == DEFAULT_TIMED_ASK_TIMEOUT_S
    )


def test_render_answer_result_timed_out():
    result = render_answer_result((), None, timed_out=True)
    assert result.success is True
    assert result.content == TIMED_OUT_RESULT_TEXT
    # 旧路径不变
    legacy = render_answer_result((), None)
    assert legacy.content == "用户未回答，请自行决定合理默认值"


def test_ask_user_tool_execute_timed_out():
    tool = AskUserQuestionTool()
    result = tool.execute(
        question="选哪个？", options=_OPTIONS, timed=True, timeout_secs=30,
        timed_out=True,
    )
    assert result.success is True
    assert result.content == TIMED_OUT_RESULT_TEXT


def test_format_late_answer_message():
    text = format_late_answer_message("req-1", "选哪个？", ["A"], "补充说明")
    assert text.startswith("【用户迟到回答 · 问题 req-1】问题：选哪个？")
    assert "选项：A" in text
    assert "补充：补充说明" in text
    assert format_late_answer_message("req-1", "q", [], None) == ""
    assert format_late_answer_message("req-1", "q", (), "  ") == ""


# ---------------------------------------------------------------------------
# QuestionGate：timed 超时 / late 登记 / TTL
# ---------------------------------------------------------------------------


def _timed_req(timeout_secs: int = 30) -> QuestionRequest:
    return QuestionRequest.create(
        question="选哪个？",
        options=_OPTIONS,
        timed=True,
        timeout_secs=timeout_secs,
    )


def test_question_request_to_dict_timed_fields_conditional():
    legacy = QuestionRequest.create(question="q", options=_OPTIONS)
    assert set(legacy.to_dict()) == {
        "request_id", "question", "header", "options",
        "multi_select", "created_at",
    }
    timed = _timed_req(45)
    payload = timed.to_dict()
    assert payload["timed"] is True
    assert payload["timeout_secs"] == 45
    assert payload["expires_at"] == pytest.approx(
        timed.created_at + 45, abs=1e-6
    )


@pytest.mark.asyncio()
async def test_gate_timed_request_timeout_answered_by_timed_out():
    gate = UserQuestionGate()
    req = _timed_req(30)

    answer = await gate.request(req, timeout=0.02)

    assert answer.answers == ()
    assert answer.answered_by == "timed_out"
    assert gate.pending() == []


@pytest.mark.asyncio()
async def test_gate_legacy_request_timeout_unchanged():
    gate = UserQuestionGate()
    req = QuestionRequest.create(question="q", options=_OPTIONS)

    answer = await gate.request(req, timeout=0.02)

    assert answer.answered_by == "timeout"


@pytest.mark.asyncio()
async def test_gate_late_answer_registry_and_handler():
    gate = UserQuestionGate()
    req = _timed_req(30)
    assert (await gate.request(req, timeout=0.02)).answered_by == "timed_out"
    calls = []

    def handler(late_req, late_answer):
        calls.append((late_req, late_answer))
        return True

    gate.register_late(req, handler)
    assert gate.late_pending() == [req]

    resolved = gate.answer(req.request_id, ["A"], "补充")
    assert resolved is True
    assert len(calls) == 1
    late_req, late_answer = calls[0]
    assert late_req.request_id == req.request_id
    assert late_answer.answers == ("A",)
    assert late_answer.custom == "补充"
    assert late_answer.answered_by == "late"
    # 单次消费：再次 answer 返回 False
    assert gate.answer(req.request_id, ["A"]) is False
    assert gate.late_pending() == []


def test_gate_late_answer_expired_or_rejected_returns_false():
    gate = UserQuestionGate()
    req = _timed_req(30)
    gate.register_late(req, lambda r, a: True, ttl=-1.0)
    assert gate.answer(req.request_id, ["A"]) is False

    req2 = _timed_req(30)
    gate.register_late(req2, lambda r, a: False)
    assert gate.answer(req2.request_id, ["A"]) is False

    req3 = _timed_req(30)

    def _boom(r, a):
        raise RuntimeError("x")

    gate.register_late(req3, _boom)
    assert gate.answer(req3.request_id, ["A"]) is False
    assert LATE_ANSWER_TTL_S > 0


def test_gate_clear_clears_late_entries():
    gate = UserQuestionGate()
    req = _timed_req(30)
    gate.register_late(req, lambda r, a: True)
    assert gate.late_pending() == [req]
    gate.clear()
    assert gate.late_pending() == []


# ---------------------------------------------------------------------------
# SageAgent：定时等待 / 迟到 handler 送达链路
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_await_question_answer_uses_timed_timeout(monkeypatch):
    from backend.core.legacy import agent as agent_mod

    gate = UserQuestionGate()
    monkeypatch.setattr(agent_mod, "get_question_gate", lambda: gate)
    agent = SageAgent()
    req = QuestionRequest(
        request_id="req-t",
        question="q",
        header=None,
        options=(),
        multi_select=False,
        created_at=0.0,
        timed=True,
        timeout_secs=0.05,
    )
    answer = await asyncio.wait_for(
        agent._await_question_answer(req), timeout=1
    )  # noqa: SLF001
    assert answer.answered_by == "timed_out"


def test_late_answer_handler_injects_steering_when_agent_active():
    agent = SageAgent()
    agent.begin_accept_steer()
    req = _timed_req(30)
    handler = agent._make_late_answer_handler(req, "sess-1")  # noqa: SLF001

    accepted = handler(
        req, QuestionAnswer(answers=("A",), custom="补充", answered_by="late")
    )

    assert accepted is True
    texts = [item.get("text", "") for item in agent._pending_user_messages]  # noqa: SLF001
    assert any(
        text.startswith(f"【用户迟到回答 · 问题 {req.request_id}】")
        and "选项：A" in text
        and "补充" in text
        for text in texts
    )
    agent.end_accept_steer()


def test_late_answer_handler_falls_back_to_delivery_ledger():
    from backend.data.agent_delivery_repo import AgentDeliveryRepository

    agent = SageAgent()  # 未打开注入窗口 → 走 agent_deliveries 账本
    req = _timed_req(30)
    handler = agent._make_late_answer_handler(req, "sess-ledger")  # noqa: SLF001

    accepted = handler(
        req, QuestionAnswer(answers=("B",), custom=None, answered_by="late")
    )

    assert accepted is True
    pending = AgentDeliveryRepository().list_pending("sess-ledger")
    assert len(pending) == 1
    item = pending[0]
    assert item.kind == "late_answer"
    assert item.handle_id == f"late-answer-{req.request_id}"
    assert "选项：B" in item.content

    # 补达文案：late_answer 直接返回正文（不套后台子代理失败前缀）
    from backend.api.chat_stream_support import _format_delivery_note

    assert _format_delivery_note(item) == item.content


def test_late_answer_handler_rejects_empty_and_missing_session():
    agent = SageAgent()
    req = _timed_req(30)
    handler = agent._make_late_answer_handler(req, None)  # noqa: SLF001
    # 空答：不生成消息
    assert (
        handler(req, QuestionAnswer(answers=(), custom=None, answered_by="late"))
        is False
    )
    # 有答但无 session 且注入窗口关闭 → False（route 返回 unknown_or_expired）
    assert (
        handler(req, QuestionAnswer(answers=("A",), custom=None, answered_by="late"))
        is False
    )


@pytest.mark.asyncio()
async def test_run_loop_timed_ask_emits_timed_event_and_registers_late(monkeypatch):
    """端到端：run_loop 定时提问到期 → pending 软结果 + 登记迟到 handler。"""
    import json

    from backend.core.legacy import agent as agent_mod
    from backend.core.legacy.llm_client import LLMResponse, LLMToolCall
    from backend.tools.ask_user_tool import ASK_USER_QUESTION_TOOL_NAME

    registered = []

    class _GateProxy(UserQuestionGate):
        async def request(self, req, timeout=None):
            await asyncio.sleep(0)
            return QuestionAnswer(
                answers=(), custom=None, answered_by="timed_out"
            )

        def register_late(self, req, handler, ttl=300.0):  # noqa: ANN001
            registered.append((req, handler))
            super().register_late(req, handler, ttl)

    proxy = _GateProxy()
    monkeypatch.setattr(agent_mod, "get_question_gate", lambda: proxy)

    tool_call = LLMToolCall(
        id="call_q1",
        name=ASK_USER_QUESTION_TOOL_NAME,
        arguments=json.dumps(
            {
                "question": "选哪个？",
                "options": _OPTIONS,
                "timed": True,
                "timeout_secs": 30,
            },
            ensure_ascii=False,
        ),
    )
    seen_tool_contents = []
    responses = [
        LLMResponse(content="", tool_calls=[tool_call]),
        LLMResponse(content="继续完成", tool_calls=[]),
    ]

    async def _chat(messages, *args, **kwargs):
        for msg in messages:
            if isinstance(msg, dict) and msg.get("role") == "tool":
                seen_tool_contents.append(msg.get("content", ""))
        return responses.pop(0)

    from unittest.mock import MagicMock

    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = _chat

    events = []
    async for evt in agent.run_loop(
        [{"role": "user", "content": "hi"}], session_id="sess-loop"
    ):
        events.append(evt)

    ask_events = [
        e for e in events if e.state.value == "ask_user_question"
    ]
    assert len(ask_events) == 1
    payload = ask_events[0].user_question
    assert payload["timed"] is True
    assert payload["timeout_secs"] == 30
    assert "expires_at" in payload
    # 到期 → 工具结果渲染 pending 软结果（agent 继续完成）
    assert any(TIMED_OUT_RESULT_TEXT in c for c in seen_tool_contents)
    assert events[-1].state.value == "done"
    # 迟到回答 handler 已登记，且经 gate.answer 可送达（run 已结束 → 账本）
    assert len(registered) == 1
    late_req, _handler = registered[0]
    assert late_req.request_id == payload["request_id"]
    assert proxy.answer(payload["request_id"], ["A"]) is True
    from backend.data.agent_delivery_repo import AgentDeliveryRepository

    pending = AgentDeliveryRepository().list_pending("sess-loop")
    assert any(item.kind == "late_answer" for item in pending)
