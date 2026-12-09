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
    # P1-2：恢复方案随事件下发；retry_count=0 → 未尝试。
    assert evt["recovery_plan"]["state"] == "not_attempted"
    assert evt["recovery_plan"]["scenario"] == "timeout"


# ---- P1-2（2026-12-09）：恢复 recipe 与账本 ----


def test_rate_limit_classification():
    out = classify_failure("HTTP 429 Too Many Requests", attempt_count=1, max_attempts=2)
    assert out["failure_class"] == "rate_limit"
    assert out["retriable"] is True
    assert out["escalation"] == "continue"
    assert out["recovery_plan"]["state"] == "attempted"


def test_provider_quota_classification():
    out = classify_failure("insufficient_quota: 余额不足", attempt_count=1, max_attempts=2)
    assert out["failure_class"] == "provider_quota"
    assert out["retriable"] is False
    assert out["escalation"] == "human"
    # 不可重试场景：尝试过即 attempted（不"耗尽"）
    assert out["recovery_plan"]["state"] == "attempted"
    assert out["recovery_plan"]["auto_attempts_allowed"] == 0


def test_recovery_state_not_attempted_attempted_exhausted():
    not_attempted = classify_failure("timed out", attempt_count=0, max_attempts=2)
    attempted = classify_failure("timed out", attempt_count=1, max_attempts=2)
    exhausted = classify_failure("timed out", attempt_count=2, max_attempts=2)
    over = classify_failure("timed out", attempt_count=3, max_attempts=2)
    assert not_attempted["recovery_plan"]["state"] == "not_attempted"
    assert attempted["recovery_plan"]["state"] == "attempted"
    assert exhausted["recovery_plan"]["state"] == "exhausted"
    assert over["recovery_plan"]["state"] == "exhausted"


def test_recovery_state_without_known_quota():
    out = classify_failure("timed out", attempt_count=1, max_attempts=None)
    assert out["recovery_plan"]["state"] == "attempted"
    assert out["recovery_plan"]["auto_attempts_allowed"] is None


def test_recovery_plan_mirrors_actions_and_escalation():
    out = classify_failure("run token budget exceeded", attempt_count=0, max_attempts=2)
    plan = out["recovery_plan"]
    assert plan["scenario"] == "budget"
    assert plan["steps"] == out["recovery_actions"]
    assert plan["escalation"] == "abort"
    assert plan["auto_attempts_allowed"] == 0


@pytest.mark.asyncio()
async def test_retry_exhausted_state_in_task_status(tmp_path, monkeypatch):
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
        retry_count=d.settings.max_retries,
    )
    d._states["t1"] = state
    d._emit_task_status(state)
    evt = d.entry_queue.get_nowait()
    assert evt["recovery_plan"]["state"] == "exhausted"
    assert evt["recovery_plan"]["attempt_count"] == d.settings.max_retries
    assert evt["recovery_plan"]["max_attempts"] == d.settings.max_retries


@pytest.mark.asyncio()
async def test_plan_failure_ledger_records_recovery(tmp_path, monkeypatch):
    """账本：_record_plan_failure 把 recovery_plan 写入 plan_json.failure。"""
    import json

    from backend.data import database as db_mod
    from backend.orchestration.chat_dispatcher import ChatDispatcher, ChatTaskState

    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()
    d = ChatDispatcher(
        stream_id="s1", entry_queue=asyncio.Queue(), run_id="orch-test"
    )
    d.init_orch_run(
        session_id="s-1",
        plan_json=json.dumps(
            {"tasks": [{"task_id": "t1", "agent_id": "writer", "goal": "G1"}]}
        ),
    )
    d._ensure_plan_loaded()
    state = ChatTaskState(
        task_id="t1",
        agent_id="writer",
        goal="G1",
        status="failed",
        error="permission denied",
        retry_count=0,
    )
    d._states["t1"] = state
    d._record_plan_failure(state)

    raw = json.loads(d._orch_run_repo.get(d.run_id).plan_json)
    recovery = raw["tasks"][0]["failure"]["recovery"]
    assert recovery["scenario"] == "permission"
    assert recovery["state"] == "not_attempted"
    assert recovery["escalation"] == "human"

