"""P2-M：plan mode 只读预检接入（plan_mode_preflight）。"""

from __future__ import annotations

import json

import pytest

from backend.orchestration import plan_mode_preflight as pmp, plan_preflight as preflight_module

pytestmark = pytest.mark.unit


def _patch_preflight(monkeypatch, result):
    captured = {}

    async def fake(message, emit=None, session_id=None):
        captured["message"] = message
        captured["emit"] = emit
        captured["session_id"] = session_id
        return result

    monkeypatch.setattr(preflight_module, "run_plan_preflight", fake)
    return captured


@pytest.mark.asyncio()
async def test_both_sections_and_client_meta(monkeypatch):
    detail = {"facts": [{"text": "关键事实"}], "fact_count": 1, "truncated": False}
    captured = _patch_preflight(
        monkeypatch,
        {
            "clarifications": ["问: 范围？\n答: 全部"],
            "scout_facts": "- 事实一\n- 事实二",
            "scout_facts_detail": detail,
        },
    )
    sentinel_emit = object()

    tail, meta = await pmp.run_plan_mode_preflight(
        "做一份计划", emit=sentinel_emit, session_id="s-1"
    )

    assert captured == {
        "message": "做一份计划",
        "emit": sentinel_emit,
        "session_id": "s-1",
    }
    assert pmp.CLARIFY_SECTION_TITLE in tail
    assert "- 问: 范围？\n  答: 全部" in tail
    assert pmp.CLARIFY_DONE_NOTE in tail
    assert pmp.SCOUT_SECTION_TITLE in tail
    assert "- 事实一" in tail
    assert meta is not None
    assert json.loads(meta)["scout_facts"]["fact_count"] == 1


@pytest.mark.asyncio()
async def test_only_scout_facts_omits_clarify_section(monkeypatch):
    _patch_preflight(monkeypatch, {"scout_facts": "- 事实"})

    tail, meta = await pmp.run_plan_mode_preflight("x")

    assert pmp.SCOUT_SECTION_TITLE in tail
    assert pmp.CLARIFY_SECTION_TITLE not in tail
    assert pmp.CLARIFY_DONE_NOTE not in tail
    assert meta is None


@pytest.mark.asyncio()
async def test_only_clarifications_omits_scout_section(monkeypatch):
    _patch_preflight(monkeypatch, {"clarifications": ["问: Q\n答: A"]})

    tail, meta = await pmp.run_plan_mode_preflight("x")

    assert pmp.CLARIFY_SECTION_TITLE in tail
    assert pmp.CLARIFY_DONE_NOTE in tail
    assert pmp.SCOUT_SECTION_TITLE not in tail
    assert meta is None


@pytest.mark.asyncio()
async def test_none_context_returns_empty(monkeypatch):
    _patch_preflight(monkeypatch, None)

    assert await pmp.run_plan_mode_preflight("x") == ("", None)


@pytest.mark.asyncio()
async def test_detail_without_facts_yields_no_meta(monkeypatch):
    _patch_preflight(
        monkeypatch,
        {"scout_facts_detail": {"facts": [], "fact_count": 0}},
    )

    tail, meta = await pmp.run_plan_mode_preflight("x")

    assert tail == ""
    assert meta is None


@pytest.mark.asyncio()
async def test_preflight_exception_fails_open(monkeypatch):
    async def boom(message, emit=None, session_id=None):
        raise RuntimeError("preflight down")

    monkeypatch.setattr(preflight_module, "run_plan_preflight", boom)

    assert await pmp.run_plan_mode_preflight("x") == ("", None)
