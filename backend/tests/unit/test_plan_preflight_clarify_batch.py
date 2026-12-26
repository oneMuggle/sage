"""2026-12-26：clarify 批量进度字段（batch_index/batch_total）测试。

独立成文件：test_plan_preflight.py 已接近 800 行架构上限，避免继续增长。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from backend.orchestration import plan_preflight
from backend.services.question_gate import UserQuestionGate
from backend.tests.unit.test_plan_preflight import FakeLLM, _collect_emit, _enable

pytestmark = pytest.mark.unit

_CLARIFY_TWO_QUESTIONS = json.dumps(
    {
        "need_clarify": True,
        "questions": [
            {
                "question": "问题一？",
                "header": "H1",
                "multi_select": False,
                "options": [
                    {"label": "A", "description": None},
                    {"label": "B", "description": None},
                ],
            },
            {
                "question": "问题二？",
                "header": "H2",
                "multi_select": False,
                "options": [
                    {"label": "A", "description": None},
                    {"label": "B", "description": None},
                ],
            },
        ],
    },
    ensure_ascii=False,
)


@pytest.mark.asyncio()
async def test_clarify_batch_fields_annotate_progress(monkeypatch):
    """连环澄清逐题附 batch_index/batch_total（0-based / 总数）。"""
    complexity_response = json.dumps(
        {"complexity": "medium", "research_needed": False, "reasoning": "test"}
    )
    client = FakeLLM(complexity_response, _CLARIFY_TWO_QUESTIONS)
    _enable(monkeypatch, client=client, plan_scout_enabled=False)
    gate = UserQuestionGate()

    async def _answer_all_pending() -> None:
        answered = 0
        for _ in range(1000):
            await asyncio.sleep(0.01)
            pending = gate.pending()
            if pending:
                req = pending[0]
                gate.answer(req.request_id, answers=[req.options[0]["label"]])
                answered += 1
                if answered >= 2:
                    return
        raise AssertionError("澄清提问未出现在 gate 中")

    monkeypatch.setattr(plan_preflight, "get_question_gate", lambda: gate)
    task = asyncio.get_running_loop().create_task(_answer_all_pending())

    events: list = []
    result = await plan_preflight.run_plan_preflight(
        "整理一份学习资料", emit=await _collect_emit(events)
    )
    await task

    assert result is not None
    ask_events = [e for e in events if e["state"] == "ask_user_question"]
    assert len(ask_events) == 2
    assert ask_events[0]["user_question"]["batch_index"] == 0
    assert ask_events[0]["user_question"]["batch_total"] == 2
    assert ask_events[1]["user_question"]["batch_index"] == 1
    assert ask_events[1]["user_question"]["batch_total"] == 2
<<<<<<< HEAD
=======


@pytest.mark.asyncio()
async def test_clarify_emits_all_questions_before_awaiting_answers(monkeypatch):
    """2026-12-26：一次问卷 —— 先发射全部 ask_user_question 事件再等应答。

    waiter 只在「两条事件都已发射且 gate 同时挂起两个请求」时才应答：
    旧串行实现（发一题等一题）永远达不到该条件 → 超时记 unanswered → 断言失败。
    """
    complexity_response = json.dumps(
        {"complexity": "medium", "research_needed": False, "reasoning": "test"}
    )
    client = FakeLLM(complexity_response, _CLARIFY_TWO_QUESTIONS)
    _enable(monkeypatch, client=client, plan_scout_enabled=False)
    monkeypatch.setenv("SAGE_ORCH_CLARIFY_TIMEOUT", "0.3")
    gate = UserQuestionGate()

    events: list = []

    async def _emit(event) -> None:
        events.append(event)

    async def _answer_when_batch_visible() -> None:
        for _ in range(400):
            await asyncio.sleep(0.005)
            asks = [e for e in events if e.get("state") == "ask_user_question"]
            pending = gate.pending()
            if len(asks) >= 2 and len(pending) >= 2:
                for req in pending:
                    gate.answer(req.request_id, answers=[req.options[0]["label"]])
                return
        raise AssertionError("批量提问未同时出现（仍为发一题等一题串行）")

    monkeypatch.setattr(plan_preflight, "get_question_gate", lambda: gate)
    waiter = asyncio.get_running_loop().create_task(_answer_when_batch_visible())

    result = await plan_preflight.run_plan_preflight("整理一份学习资料", emit=_emit)
    await waiter

    assert result is not None
    clarifications = result["clarifications"]
    assert len(clarifications) == 2
    # 两题都在同一窗口内被应答（无超时占位「合理默认值」）
    assert all("合理默认" not in c for c in clarifications), clarifications
    assert all("A" in c for c in clarifications), clarifications
>>>>>>> origin/main
