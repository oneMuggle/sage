"""修订教练单元测试。"""

import pytest

from backend.research_pipeline.pipeline_state_machine import MAX_REVISION_ROUNDS
from backend.revision_coach.coach import (
    CoachError,
    coach_turn,
    complete_round,
    next_round,
    remaining_rounds,
    start_session,
)
from backend.revision_coach.models import CoachStatus, TurnRole

ROADMAP = ["补充对照实验", "改写讨论部分"]


async def _echo(prompt):
    return "你觉得这处改动具体落在哪一段？"


async def _boom(prompt):
    raise RuntimeError("llm down")


async def test_start_session_opens_first_round():
    session = await start_session("p1", "标题", ROADMAP)
    assert session.status == CoachStatus.ACTIVE
    assert session.current_round == 1
    assert len(session.rounds) == 1
    assert session.open_round is not None
    assert session.open_round.round_number == 1
    assert session.turn_count == 1
    assert session.turns[0].role == TurnRole.COACH


async def test_start_session_without_llm_uses_fallback_opening():
    session = await start_session("p1", "标题", ROADMAP)
    assert "补充对照实验" in session.turns[0].content


async def test_start_session_with_llm_uses_llm_opening():
    session = await start_session("p1", "标题", ROADMAP, llm_call=_echo)
    assert session.turns[0].content == "你觉得这处改动具体落在哪一段？"


async def test_coach_turn_appends_user_and_coach():
    session = await start_session("p1", "标题", ROADMAP)
    updated = await coach_turn(session, "我觉得实验设计有问题", llm_call=_echo)
    assert updated.turn_count == 3
    assert updated.turns[1].role == TurnRole.USER
    assert updated.turns[1].content == "我觉得实验设计有问题"
    assert updated.turns[2].role == TurnRole.COACH


async def test_coach_turn_without_llm_uses_fallback():
    session = await start_session("p1", "标题", ROADMAP)
    updated = await coach_turn(session, "回答")
    assert updated.turn_count == 3
    assert updated.turns[2].content


async def test_coach_turn_on_closed_session_raises():
    session = await start_session("p1", "标题", ROADMAP)
    closed = await complete_round(session, ["补充对照实验"])
    with pytest.raises(CoachError):
        await coach_turn(closed, "还想说点什么")


async def test_complete_round_closes_round():
    session = await start_session("p1", "标题", ROADMAP)
    session = await coach_turn(session, "我的想法是……", llm_call=_echo)
    closed = await complete_round(session, ["补充对照实验"], llm_call=_echo)
    assert closed.status == CoachStatus.ROUND_COMPLETED
    assert closed.open_round is None
    assert closed.rounds[0].is_closed
    assert closed.rounds[0].addressed_titles == ("补充对照实验",)
    assert closed.rounds[0].delta_summary


async def test_complete_round_without_open_round_raises():
    session = await start_session("p1", "标题", ROADMAP)
    closed = await complete_round(session)
    with pytest.raises(CoachError):
        await complete_round(closed)


async def test_next_round_opens_second_round():
    session = await start_session("p1", "标题", ROADMAP)
    closed = await complete_round(session)
    second = next_round(closed)
    assert second.status == CoachStatus.ACTIVE
    assert second.current_round == 2
    assert len(second.rounds) == 2
    assert second.open_round is not None
    assert second.open_round.round_number == 2


async def test_next_round_requires_completed_status():
    session = await start_session("p1", "标题", ROADMAP)
    with pytest.raises(CoachError):
        next_round(session)


async def test_hard_cap_two_rounds():
    session = await start_session("p1", "标题", ROADMAP)
    assert remaining_rounds(session) == MAX_REVISION_ROUNDS - 1
    closed = await complete_round(session)
    second = next_round(closed)
    assert remaining_rounds(second) == 0
    final = await complete_round(second)
    assert final.status == CoachStatus.MAX_ROUNDS_REACHED
    with pytest.raises(CoachError):
        next_round(final)


async def test_round_turn_slicing():
    session = await start_session("p1", "标题", ROADMAP)
    session = await coach_turn(session, "第一轮发言", llm_call=_echo)
    closed = await complete_round(session)
    second = next_round(closed)
    assert second.rounds[0].end_turn_index == 3
    assert second.rounds[1].start_turn_index == 3


async def test_llm_failure_degrades_gracefully():
    session = await start_session("p1", "标题", ROADMAP, llm_call=_boom)
    assert session.turns[0].content
    updated = await coach_turn(session, "回答", llm_call=_boom)
    assert updated.turn_count == 3


async def test_session_to_dict():
    session = await start_session("p1", "标题", ROADMAP)
    data = session.to_dict()
    assert data["project_id"] == "p1"
    assert data["status"] == "active"
    assert len(data["turns"]) == 1
    assert len(data["rounds"]) == 1


async def test_start_session_accepts_max_rounds():
    session = await start_session("p1", "标题", ROADMAP, max_rounds=3)
    assert session.max_rounds == 3
    assert session.to_dict()["max_rounds"] == 3
    assert remaining_rounds(session) == 2


async def test_session_max_rounds_allows_three_rounds():
    session = await start_session("p1", "标题", ROADMAP, max_rounds=3)
    closed = await complete_round(session)
    assert closed.status == CoachStatus.ROUND_COMPLETED
    second = next_round(closed)
    closed2 = await complete_round(second)
    assert closed2.status == CoachStatus.ROUND_COMPLETED
    third = next_round(closed2)
    assert third.current_round == 3
    final = await complete_round(third)
    assert final.status == CoachStatus.MAX_ROUNDS_REACHED
    with pytest.raises(CoachError):
        next_round(final)


async def test_start_session_rejects_bad_max_rounds():
    for bad in (0, 6):
        with pytest.raises(CoachError):
            await start_session("p1", "标题", ROADMAP, max_rounds=bad)
