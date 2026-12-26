# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""M8 回归：验证 FAIL 连续计数 + 升级指令块（bounded retry 依据）。"""

from __future__ import annotations

import asyncio

import pytest

from backend.orchestration.review import (
    apply_verification_streak,
    verification_escalation_note,
)

pytestmark = pytest.mark.unit


def test_streak_increments_on_fail_and_resets_on_pass():
    v1 = apply_verification_streak(None, {"status": "FAIL", "reason": "tasks_failed"})
    assert v1["failure_streak"] == 1
    v2 = apply_verification_streak(v1, {"status": "FAIL", "reason": "assertions_failed"})
    assert v2["failure_streak"] == 2
    ok = apply_verification_streak(v2, {"status": "PASS"})
    assert ok["failure_streak"] == 0
    partial = apply_verification_streak(v2, {"status": "PARTIAL"})
    assert partial["failure_streak"] == 0
    # 不修改入参
    assert v1["failure_streak"] == 1


def test_escalation_note_only_after_limit():
    assert verification_escalation_note(None) == ""
    assert verification_escalation_note({"status": "PASS", "failure_streak": 5}) == ""
    assert verification_escalation_note({"status": "FAIL", "failure_streak": 1}) == ""
    note = verification_escalation_note({"status": "FAIL", "failure_streak": 2})
    assert "连续 2 次 FAIL" in note
    assert "停止重试" in note
    assert "禁止把 FAIL 当成功汇总" in note
    # 自定义上限
    assert verification_escalation_note({"status": "FAIL", "failure_streak": 1}, limit=1)


def test_dispatcher_record_verification_tracks_streak(tmp_path, monkeypatch):
    from backend.data import database as db_mod
    from backend.orchestration.chat_dispatcher import ChatDispatcher

    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "verify.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()
    d = ChatDispatcher(stream_id="s1", entry_queue=asyncio.Queue(), run_id="orch-verify-test")

    d._record_plan_verification({"status": "FAIL", "reason": "tasks_failed", "evidence": []})
    assert d._plan_verification["failure_streak"] == 1
    d._record_plan_verification({"status": "FAIL", "reason": "assertions_failed", "evidence": []})
    assert d._plan_verification["failure_streak"] == 2
    d._record_plan_verification({"status": "PASS", "reason": "passed"})
    assert d._plan_verification["failure_streak"] == 0
