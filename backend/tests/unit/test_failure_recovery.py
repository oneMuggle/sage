"""失败分类与恢复动作单元测试（编排闭环 M14）。"""

from __future__ import annotations

import asyncio

import pytest

from backend.orchestration.failure_recovery import classify_failure


def test_timeout_classification():
    out = classify_failure("asyncio.TimeoutError: subtask timed out")
    assert out["failure_class"] == "timeout"
    assert [a["action"] for a in out["recovery_actions"]] == ["retry", "skip"]


def test_permission_classification():
    out = classify_failure("permission denied: destructive command")
    assert out["failure_class"] == "permission"
    assert "request_approval" in [a["action"] for a in out["recovery_actions"]]


def test_blocked_by_failed_classification():
    out = classify_failure("blocked_by_failed: t1")
    assert out["failure_class"] == "blocked_by_failed"
    assert [a["action"] for a in out["recovery_actions"]] == ["retry_upstream", "skip"]


def test_budget_classification():
    out = classify_failure("run token budget exceeded")
    assert out["failure_class"] == "budget"
    assert [a["action"] for a in out["recovery_actions"]] == ["reduce_scope", "cancel"]


def test_context_overflow_classification():
    out = classify_failure("context length exceeded the model window")
    assert out["failure_class"] == "context_overflow"
    assert [a["action"] for a in out["recovery_actions"]] == [
        "retry_with_compaction",
        "cancel",
    ]


def test_unknown_fallback():
    out = classify_failure("weird boom")
    assert out["failure_class"] == "unknown"
    assert [a["action"] for a in out["recovery_actions"]] == ["retry", "skip", "cancel"]


def test_none_error_is_unknown():
    out = classify_failure(None)
    assert out["failure_class"] == "unknown"


@pytest.mark.asyncio()
async def test_failed_task_status_carries_recovery_actions(tmp_path, monkeypatch):
    """集成：task_status(failed) 事件携带 failure_class + recovery_actions。"""
    from backend.data import database as db_mod
    from backend.orchestration.chat_dispatcher import ChatDispatcher, ChatTaskState

    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()
    d = ChatDispatcher(
        stream_id="s1", entry_queue=asyncio.Queue(), run_id="orch-test"
    )
    state = ChatTaskState(
        task_id="t1",
        agent_id="writer",
        goal="G",
        status="failed",
        error="subtask timed out",
    )
    d._states["t1"] = state
    d._emit_task_status(state)
    evt = d.entry_queue.get_nowait()
    assert evt["failure_class"] == "timeout"
    assert [a["action"] for a in evt["recovery_actions"]] == ["retry", "skip"]

