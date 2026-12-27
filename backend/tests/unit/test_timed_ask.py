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


def test_format_late_answer_message_truncates_within_cap():
    from backend.tools.ask_user_tool import MAX_LATE_ANSWER_CHARS

    text = format_late_answer_message(
        "req-1", "q", ["A"], "长" * (MAX_LATE_ANSWER_CHARS * 2)
    )
    assert len(text) <= MAX_LATE_ANSWER_CHARS
    assert text.endswith("…（已截断）")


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


def test_question_request_to_dict_batch_fields_conditional():
    """2026-12-26：批量澄清进度字段可选附加（无批量上下文时旧键集逐字不变）。"""
    plain = QuestionRequest.create(question="q", options=_OPTIONS)
    payload = plain.to_dict()
    assert "batch_index" not in payload
    assert "batch_total" not in payload

    batched = QuestionRequest.create(
        question="q", options=_OPTIONS, batch_index=1, batch_total=3
    )
    bp = batched.to_dict()
    assert bp["batch_index"] == 1
    assert bp["batch_total"] == 3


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


# ---------------------------------------------------------------------------
# 独立评审修复回归（H1 / M1 / M2 / M3 / M4 / L1 / L2）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_gate_request_registers_late_handler_atomically_on_timeout():
    """M1：gate.request 超时分支同步登记迟到表 —— 返回后立刻可 late 命中。"""
    gate = UserQuestionGate()
    req = _timed_req(30)
    calls = []

    def handler(late_req, late_answer):
        calls.append((late_req, late_answer))
        return True

    answer = await gate.request(req, timeout=0.01, late_handler=handler)
    assert answer.answered_by == "timed_out"
    # 无需再调 register_late：迟到表已原子登记
    assert gate.late_pending() == [req]
    assert gate.answer(req.request_id, ["A"]) is True
    assert len(calls) == 1


@pytest.mark.asyncio()
async def test_gate_request_does_not_register_late_on_gui_answer():
    gate = UserQuestionGate()
    req = _timed_req(30)
    seen = []

    def handler(late_req, late_answer):
        seen.append(late_answer)
        return True

    task = asyncio.ensure_future(
        gate.request(req, timeout=5, late_handler=handler)
    )
    await asyncio.sleep(0)
    assert gate.answer(req.request_id, ["A"]) is True
    answer = await task
    assert answer.answered_by == "gui"
    assert gate.late_pending() == []
    assert seen == []


def test_gate_late_retry_kept_on_handler_failure_and_consumed_on_empty():
    """L1：非空答案 + handler 失败 → 保留条目可重试；空答案 → 消费。"""
    gate = UserQuestionGate()
    req = _timed_req(30)
    attempts = []

    def flaky(late_req, late_answer):
        attempts.append(late_answer)
        return len(attempts) > 1  # 首次失败，二次成功

    gate.register_late(req, flaky)
    assert gate.answer(req.request_id, ["A"]) is False
    assert gate.late_pending() == [req]  # 保留可重试
    assert gate.answer(req.request_id, ["A"]) is True
    assert gate.late_pending() == []

    # 空答案 + handler 拒绝 → 消费条目（不保留）
    req2 = _timed_req(30)
    gate.register_late(req2, lambda r, a: False)
    assert gate.answer(req2.request_id, []) is False
    assert gate.late_pending() == []


def test_gate_late_registry_capped(monkeypatch):
    """M3：迟到表容量上限（超限淘汰最早过期条目）。"""
    from backend.services import question_gate as qg

    gate = UserQuestionGate()
    monkeypatch.setattr(qg, "MAX_LATE_ENTRIES", 3)
    reqs = [_timed_req(30) for _ in range(5)]
    for req in reqs:
        gate.register_late(req, lambda r, a: True)
    kept = gate.late_pending()
    assert len(kept) == 3
    assert reqs[0] not in kept
    assert reqs[-1] in kept


def test_question_request_to_dict_exposes_late_expires_at():
    """L2：迟到窗口截止随 to_dict 下发（仅 timed 提问）。"""
    timed = _timed_req(30)
    payload = timed.to_dict()
    assert payload["late_expires_at"] == pytest.approx(
        payload["expires_at"] + LATE_ANSWER_TTL_S, abs=1e-6
    )
    legacy = QuestionRequest.create(question="q", options=_OPTIONS)
    assert "late_expires_at" not in legacy.to_dict()


@pytest.mark.asyncio()
async def test_late_answer_steering_drain_marks_ledger_delivered():
    """H1 正向：写前账本 + steering 真正 drain 进上下文 → 回执标记 delivered。"""
    import uuid

    from backend.api.chat_stream_support import deliver_pending_agent_notes
    from backend.data.agent_delivery_repo import AgentDeliveryRepository

    session_id = f"sess-h1a-{uuid.uuid4().hex[:8]}"
    agent = SageAgent()
    agent.begin_accept_steer()
    assert deliver_pending_agent_notes(agent, session_id) == 0  # 注册交付回执

    req = _timed_req(30)
    handler = agent._make_late_answer_handler(req, session_id)  # noqa: SLF001
    assert (
        handler(req, QuestionAnswer(answers=("A",), custom=None, answered_by="late"))
        is True
    )

    repo = AgentDeliveryRepository()
    assert len(repo.list_pending(session_id)) == 1  # 写前账本先落 pending

    drained = agent._drain_pending_user_messages()  # noqa: SLF001
    assert any("选项：A" in item["text"] for item in drained)
    # drain 回执 → 账本标记 delivered
    assert repo.list_pending(session_id) == []
    agent.end_accept_steer()


@pytest.mark.asyncio()
async def test_late_answer_ledger_redelivered_when_run_clears_undrained_steering():
    """H1：注入的 steering 若被 run 收尾清空（未 drain），账本仍 pending，
    下一轮 deliver_pending_agent_notes 补达，drain 后标记 delivered。"""
    import uuid

    from backend.api.chat_stream_support import deliver_pending_agent_notes
    from backend.data.agent_delivery_repo import AgentDeliveryRepository

    session_id = f"sess-h1-{uuid.uuid4().hex[:8]}"
    agent = SageAgent()
    agent.begin_accept_steer()
    req = _timed_req(30)
    handler = agent._make_late_answer_handler(req, session_id)  # noqa: SLF001
    assert (
        handler(req, QuestionAnswer(answers=("A",), custom=None, answered_by="late"))
        is True
    )
    # run 收尾：未 drain 的 steering 被清空（run_loop finally / end_accept_steer）
    agent.end_accept_steer()

    repo = AgentDeliveryRepository()
    pending = repo.list_pending(session_id)
    assert [p.kind for p in pending] == ["late_answer"]
    assert pending[0].delivery_id

    # 同一 request 再次投递（幂等重试）不会在账本产生重复记录
    agent.begin_accept_steer()
    assert (
        handler(req, QuestionAnswer(answers=("A",), custom=None, answered_by="late"))
        is True
    )
    assert len(repo.list_pending(session_id)) == 1

    # 下一轮：begin_accept_steer 后补达 → system notes（带 delivery_id）
    injected = deliver_pending_agent_notes(agent, session_id)
    assert injected == 1
    notes = agent._drain_pending_system_notes()  # noqa: SLF001
    assert any("选项：A" in note for note in notes)
    assert repo.list_pending(session_id) == []
    agent.end_accept_steer()


@pytest.mark.asyncio()
async def test_timed_out_does_not_count_as_consecutive_unanswered(monkeypatch):
    """M2：timed_out 是正常「到期先继续」路径 —— 不占连续未应答配额。"""
    import json
    from unittest.mock import MagicMock

    from backend.core.legacy.llm_client import LLMResponse, LLMToolCall
    from backend.tools.ask_user_tool import ASK_USER_QUESTION_TOOL_NAME

    def _ask_tool_call(call_id: str) -> LLMToolCall:
        return LLMToolCall(
            id=call_id,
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

    responses = [
        LLMResponse(content="", tool_calls=[_ask_tool_call("call_q1")]),
        LLMResponse(content="", tool_calls=[_ask_tool_call("call_q2")]),
        LLMResponse(content="完成", tool_calls=[]),
    ]

    async def _chat(messages, *args, **kwargs):
        return responses.pop(0)

    agent = SageAgent()
    agent.llm_client = MagicMock()
    agent.llm_client.chat = _chat

    async def _fake_await(req, session_id=None):
        await asyncio.sleep(0)
        return QuestionAnswer(answers=(), custom=None, answered_by="timed_out")

    monkeypatch.setattr(agent, "_await_question_answer", _fake_await)

    events = []
    async for evt in agent.run_loop(
        [{"role": "user", "content": "hi"}], session_id="sess-m2"
    ):
        events.append(evt)

    assert events[-1].state.value == "done"
    # 两次 timed_out 均不累加连续未应答计数
    assert agent._consecutive_unanswered == 0  # noqa: SLF001


# ---------------------------------------------------------------------------
# 2026-12-26：迟到回答泛化 —— 非 timed 提问超时同样登记 late handler
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_gate_request_registers_late_handler_for_legacy_on_timeout():
    """非 timed 提问超时（answered_by=timeout）也登记迟到表，迟到补答同通道。"""
    gate = UserQuestionGate()
    req = QuestionRequest.create(question="q", options=_OPTIONS)
    calls = []

    def handler(late_req, late_answer):
        calls.append((late_req, late_answer))
        return True

    answer = await gate.request(req, timeout=0.01, late_handler=handler)
    assert answer.answered_by == "timeout"
    assert gate.late_pending() == [req]

    assert gate.answer(req.request_id, ["A"], "补充") is True
    assert len(calls) == 1
    late_req, late_answer = calls[0]
    assert late_req.request_id == req.request_id
    assert late_answer.answered_by == "late"
    assert gate.late_pending() == []


@pytest.mark.asyncio()
async def test_await_question_answer_registers_late_for_legacy_timeout(monkeypatch):
    """agent._await_question_answer 对非 timed 提问也透传 late_handler。"""
    from backend.core.legacy import agent as agent_mod

    gate = UserQuestionGate()
    monkeypatch.setattr(agent_mod, "get_question_gate", lambda: gate)
    agent = SageAgent()
    agent.question_timeout = 0.05
    req = QuestionRequest(
        request_id="req-legacy-late",
        question="q",
        header=None,
        options=(),
        multi_select=False,
        created_at=0.0,
    )
    answer = await asyncio.wait_for(
        agent._await_question_answer(req), timeout=1
    )  # noqa: SLF001
    assert answer.answered_by == "timeout"
    assert [r.request_id for r in gate.late_pending()] == ["req-legacy-late"]


# ---------------------------------------------------------------------------
# 2026-12-27：snooze（首次有效操作 → 暂缓自动超时）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_gate_snooze_defers_timeout_until_answered():
    """snooze 后跳过剩余超时（等待不按 timeout 收口），answer 仍可唤醒。"""
    gate = UserQuestionGate()
    req = QuestionRequest.create(question="q", options=_OPTIONS)
    task = asyncio.get_running_loop().create_task(gate.request(req, timeout=0.05))
    await asyncio.sleep(0.02)
    assert gate.snooze(req.request_id) is True
    await asyncio.sleep(0.1)  # 越过原 timeout 也未收口
    assert not task.done()
    assert gate.answer(req.request_id, ["A"]) is True
    answer = await asyncio.wait_for(task, timeout=1)
    assert answer.answered_by == "gui"
    assert answer.answers == ("A",)


def test_gate_snooze_unknown_returns_false():
    gate = UserQuestionGate()
    assert gate.snooze("no-such-id") is False


@pytest.mark.asyncio()
async def test_gate_snooze_hard_cap_bounds_wait(monkeypatch):
    """硬上限：snooze 后无人应答 → 到 SNOOZE_HARD_CAP_S 仍按超时收口（不永久挂起）。"""
    from backend.services import question_gate as qg

    monkeypatch.setattr(qg, "SNOOZE_HARD_CAP_S", 0.2)
    gate = UserQuestionGate()
    req = QuestionRequest.create(question="q", options=_OPTIONS)
    task = asyncio.get_running_loop().create_task(gate.request(req, timeout=0.05))
    await asyncio.sleep(0.01)
    assert gate.snooze(req.request_id) is True
    answer = await asyncio.wait_for(task, timeout=1)
    assert answer.answered_by == "timeout"
    assert answer.answers == ()
