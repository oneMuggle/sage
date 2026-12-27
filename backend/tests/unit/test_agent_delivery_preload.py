"""后台子代理结果补达测试（P1-1，2026-12-09）。

补达语义：笔记注入携带 delivery_id，delivered 在 drain 回执时标记；
注入被拒/异常保持 pending 留待下一轮。
"""

from __future__ import annotations

from typing import List, Optional, Tuple

import pytest

from backend.api.chat_stream_support import deliver_pending_agent_notes
from backend.data import database as db_mod


@pytest.fixture(autouse=True)
def _db(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    monkeypatch.setenv("SAGE_DB_PATH", str(db))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()


class _FakeAgent:
    def __init__(self, accept: bool = True, raise_on_inject: bool = False) -> None:
        self.accept = accept
        self.raise_on_inject = raise_on_inject
        self.notes: List[Tuple[str, Optional[str]]] = []
        self.ack_hook = None

    def set_delivery_ack(self, hook) -> None:
        self.ack_hook = hook

    def inject_system_note(self, note: str, delivery_id: Optional[str] = None) -> bool:
        if self.raise_on_inject:
            raise RuntimeError("inject boom")
        if not self.accept:
            return False
        self.notes.append((note, delivery_id))
        return True


def _repo():
    from backend.data.agent_delivery_repo import AgentDeliveryRepository

    return AgentDeliveryRepository()


@pytest.fixture()
def pending_rows():
    repo = _repo()
    repo.record(
        session_id="s-1",
        handle_id="bg-1",
        kind="completed",
        description="first task",
        content="answer-1",
    )
    repo.record(
        session_id="s-1",
        handle_id="bg-2",
        kind="failed",
        description="second task",
        content="boom",
    )
    return repo


def test_preload_injects_with_delivery_ids_then_ack_marks_delivered(pending_rows):
    agent = _FakeAgent(accept=True)

    injected = deliver_pending_agent_notes(agent, "s-1")

    assert injected == 2
    assert agent.ack_hook is not None  # 回执已注册（本轮新完成结果同样适用）
    assert any("补达" in note and "answer-1" in note for note, _ in agent.notes)
    assert any("补达" in note and "boom" in note for note, _ in agent.notes)
    ids = [delivery_id for _, delivery_id in agent.notes]
    assert all(ids)
    # drain 前仍为 pending（崩溃窗口保持可补达）
    assert len(pending_rows.list_pending("s-1")) == 2

    agent.ack_hook(ids)
    assert pending_rows.list_pending("s-1") == []
    # 二次补达不重投
    assert deliver_pending_agent_notes(agent, "s-1") == 0


def test_rejected_injection_keeps_pending(pending_rows):
    agent = _FakeAgent(accept=False)

    assert deliver_pending_agent_notes(agent, "s-1") == 0
    assert len(pending_rows.list_pending("s-1")) == 2


def test_inject_exception_is_fail_open(pending_rows):
    agent = _FakeAgent(raise_on_inject=True)

    assert deliver_pending_agent_notes(agent, "s-1") == 0
    assert len(pending_rows.list_pending("s-1")) == 2


def test_list_pending_failure_is_fail_open(monkeypatch):
    from backend.data.agent_delivery_repo import AgentDeliveryRepository

    def _boom(self, *_args, **_kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(AgentDeliveryRepository, "list_pending", _boom)
    assert deliver_pending_agent_notes(_FakeAgent(), "s-1") == 0


def test_no_pending_is_noop():
    agent = _FakeAgent(accept=True)
    assert deliver_pending_agent_notes(agent, "s-empty") == 0
    # 即使无 pending 也注册回执（本轮运行期新完成的后台结果同样需要）
    assert agent.ack_hook is not None


def test_agent_without_injection_skips():
    class _Bare:
        pass

    assert deliver_pending_agent_notes(_Bare(), "s-1") == 0


def test_formats_cancelled_note():
    from backend.api.chat_stream_support import _format_delivery_note

    repo = _repo()
    repo.record(
        session_id="s-2",
        handle_id="bg-3",
        kind="cancelled",
        description="cancelled task",
        content="",
    )
    item = repo.list_pending("s-2")[0]
    note = _format_delivery_note(item)
    assert "已取消" in note
    assert "cancelled task" in note
