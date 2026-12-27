"""后台子代理交付账本生产端测试（P1-1，2026-12-09）。

写侧语义：record（write-ahead）→ claim → 注入（携带 delivery_id）。
delivered 由 drain 回执标记，不在生产端立即标记。
"""

from __future__ import annotations

import asyncio
from typing import List, Optional, Tuple

import pytest

from backend.data import database as db_mod
from backend.tools import agent_background
from backend.tools.base import ToolResult


@pytest.fixture(autouse=True)
def _db(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    monkeypatch.setenv("SAGE_DB_PATH", str(db))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()
    agent_background.reset_background_state()


class _FakeTool:
    def __init__(self, result: Optional[ToolResult] = None, exc: Optional[Exception] = None):
        self._result = result
        self._exc = exc

    async def execute_async(self, **_kwargs) -> ToolResult:
        if self._exc is not None:
            raise self._exc
        assert self._result is not None
        return self._result


class _FakeAgent:
    def __init__(self, accept: bool = True) -> None:
        self.accept = accept
        self.notes: List[Tuple[str, Optional[str]]] = []
        self.ack_hook = None

    def set_delivery_ack(self, hook) -> None:
        self.ack_hook = hook

    def inject_system_note(self, note: str, delivery_id: Optional[str] = None) -> bool:
        if not self.accept:
            return False
        self.notes.append((note, delivery_id))
        return True


def _rows(handle_id: str):
    from backend.data.agent_delivery_repo import AgentDeliveryRepository

    return AgentDeliveryRepository().db.get_connection().execute(
        "SELECT status, kind, content FROM agent_deliveries WHERE handle_id = ?",
        (handle_id,),
    ).fetchall()


@pytest.mark.asyncio()
async def test_completed_result_pending_until_drain_ack():
    from backend.api.chat_stream_support import _mark_deliveries_delivered

    agent = _FakeAgent(accept=True)
    # 真实链路中由 deliver_pending_agent_notes 在轮次起始注册回执。
    agent.set_delivery_ack(_mark_deliveries_delivered)
    tool = _FakeTool(ToolResult(success=True, content={"answer": "done"}))

    await agent_background._run_background(
        tool, "bg-accept", "stream-1", "desc", "prompt", None, agent,
        session_id="s-1",
    )

    assert len(agent.notes) == 1
    note, delivery_id = agent.notes[0]
    assert "后台子代理完成" in note
    assert delivery_id is not None
    # 注入被接受但尚未 drain → 仍为 pending（HIGH 修复：崩溃窗口不丢）
    assert [row["status"] for row in _rows("bg-accept")] == ["pending"]

    # drain 回执 → delivered
    agent.ack_hook([delivery_id])
    assert [row["status"] for row in _rows("bg-accept")] == ["delivered"]


@pytest.mark.asyncio()
async def test_rejected_injection_leaves_pending_for_replay():
    agent = _FakeAgent(accept=False)
    tool = _FakeTool(ToolResult(success=True, content={"answer": "later"}))

    await agent_background._run_background(
        tool, "bg-reject", "stream-1", "desc", "prompt", None, agent,
        session_id="s-1",
    )

    pending = _rows("bg-reject")
    assert len(pending) == 1
    assert pending[0]["status"] == "pending"
    assert pending[0]["kind"] == "completed"
    assert pending[0]["content"] == "later"


@pytest.mark.asyncio()
async def test_failed_result_recorded_as_failed_kind():
    agent = _FakeAgent(accept=False)
    tool = _FakeTool(ToolResult(success=False, error="boom"))

    await agent_background._run_background(
        tool, "bg-fail", "stream-1", "desc", "prompt", None, agent,
        session_id="s-1",
    )

    pending = _rows("bg-fail")
    assert len(pending) == 1
    assert pending[0]["kind"] == "failed"
    assert pending[0]["content"] == "boom"


@pytest.mark.asyncio()
async def test_cancelled_records_cancelled_kind():
    agent = _FakeAgent(accept=False)
    tool = _FakeTool(exc=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await agent_background._run_background(
            tool, "bg-cancel", "stream-1", "desc", "prompt", None, agent,
            session_id="s-1",
        )

    rows = _rows("bg-cancel")
    assert len(rows) == 1
    assert rows[0]["kind"] == "cancelled"
    assert rows[0]["status"] == "pending"


@pytest.mark.asyncio()
async def test_suppressed_notification_marks_dropped(monkeypatch):
    monkeypatch.setattr(agent_background, "_claim_job_notification", lambda _job: False)
    agent = _FakeAgent(accept=True)
    tool = _FakeTool(ToolResult(success=True, content={"answer": "suppressed"}))

    await agent_background._run_background(
        tool, "bg-suppressed", "stream-1", "desc", "prompt", None, agent,
        session_id="s-1",
    )

    assert agent.notes == []
    rows = _rows("bg-suppressed")
    assert len(rows) == 1
    assert rows[0]["status"] == "dropped"


@pytest.mark.asyncio()
async def test_ledger_failure_does_not_break_completion(monkeypatch):
    from backend.data.agent_delivery_repo import AgentDeliveryRepository

    def _boom(self, **_kwargs):
        raise RuntimeError("ledger down")

    monkeypatch.setattr(AgentDeliveryRepository, "record", _boom)
    agent = _FakeAgent(accept=True)
    tool = _FakeTool(ToolResult(success=True, content={"answer": "still works"}))

    # 账本故障 → fail-open：通知照常注入，任务收尾不抛错。
    await agent_background._run_background(
        tool, "bg-boom", "stream-1", "desc", "prompt", None, agent,
        session_id="s-1",
    )

    assert len(agent.notes) == 1
    assert agent.notes[0][1] is None  # 账本失败 → 无 delivery_id


@pytest.mark.asyncio()
async def test_no_session_id_skips_ledger():
    agent = _FakeAgent(accept=False)
    tool = _FakeTool(ToolResult(success=True, content={"answer": "x"}))

    await agent_background._run_background(
        tool, "bg-nosession", "stream-1", "desc", "prompt", None, agent,
        session_id=None,
    )

    assert _rows("bg-nosession") == []


def test_notify_returns_false_without_agent():
    assert agent_background._notify_main_agent(None, "note") is False


def test_notify_passes_delivery_id_when_supported():
    class _Agent:
        def __init__(self):
            self.seen = None

        def inject_system_note(self, note, delivery_id=None):
            self.seen = (note, delivery_id)
            return True

    agent = _Agent()
    assert agent_background._notify_main_agent(agent, "note", delivery_id="d1") is True
    assert agent.seen == ("note", "d1")
