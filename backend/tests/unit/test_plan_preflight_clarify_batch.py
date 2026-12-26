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
