from __future__ import annotations

from typing import List
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.core.legacy.llm_client import LLMResponse
from backend.research_ideation.intent_detector import detect_intent
from backend.research_ideation.models import IdeationTurn, UserIntent


def _make_response(content: str) -> LLMResponse:
    return LLMResponse(content=content)


def _make_turns(n: int) -> List[IdeationTurn]:
    return [
        IdeationTurn(
            role="user" if i % 2 == 0 else "agent",
            content=f"turn {i + 1}",
            turn_number=i + 1,
        )
        for i in range(n)
    ]


@pytest.mark.asyncio()
async def test_detect_intent_exploring_stays_exploring():
    llm_client = MagicMock()
    llm_client.chat = AsyncMock(
        return_value=_make_response('{"intent": "exploring"}')
    )
    turns = _make_turns(3)
    result = await detect_intent(llm_client, turns, UserIntent.EXPLORING)
    assert result == UserIntent.EXPLORING


@pytest.mark.asyncio()
async def test_detect_intent_exploring_to_converging():
    llm_client = MagicMock()
    llm_client.chat = AsyncMock(
        return_value=_make_response('{"intent": "converging"}')
    )
    turns = _make_turns(3)
    result = await detect_intent(llm_client, turns, UserIntent.EXPLORING)
    assert result == UserIntent.CONVERGING


@pytest.mark.asyncio()
async def test_detect_intent_converging_stays_converging():
    llm_client = MagicMock()
    llm_client.chat = AsyncMock(
        return_value=_make_response('{"intent": "exploring"}')
    )
    turns = _make_turns(3)
    result = await detect_intent(llm_client, turns, UserIntent.CONVERGING)
    assert result == UserIntent.CONVERGING


@pytest.mark.asyncio()
async def test_detect_intent_invalid_json_returns_current():
    llm_client = MagicMock()
    llm_client.chat = AsyncMock(return_value=_make_response("not json"))
    turns = _make_turns(3)
    result = await detect_intent(llm_client, turns, UserIntent.EXPLORING)
    assert result == UserIntent.EXPLORING


@pytest.mark.asyncio()
async def test_detect_intent_uses_last_six_turns():
    llm_client = MagicMock()
    llm_client.chat = AsyncMock(
        return_value=_make_response('{"intent": "converging"}')
    )
    turns = _make_turns(10)
    await detect_intent(llm_client, turns, UserIntent.EXPLORING)
    call_args = llm_client.chat.call_args
    messages = call_args.kwargs["messages"]
    user_msg = messages[-1]["content"]
    assert "turn 5" in user_msg
    assert "turn 4" not in user_msg
