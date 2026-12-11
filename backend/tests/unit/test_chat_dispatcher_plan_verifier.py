"""计划级 verifier 强化单测（P1-6，2026-12-11）。

覆盖：确定性 gate 短路 reviewer / reviewer 回退 / 计划冻结一次写入。
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

from backend.data import database as db_mod
from backend.orchestration.chat_dispatcher import ChatDispatcher, ChatTaskState


def _mk_dispatcher(tmp_path, monkeypatch, plan=None):
    db = tmp_path / "test.db"
    monkeypatch.setenv("SAGE_DB_PATH", str(db))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()
    d = ChatDispatcher(stream_id="s1", entry_queue=asyncio.Queue(), run_id="orch-pv")
    tasks = plan or [{"task_id": "t1", "agent_id": "writer", "goal": "G1"}]
    d.init_orch_run(
        session_id="s-1",
        plan_json=json.dumps({"tasks": tasks}, ensure_ascii=False),
    )
    d._ensure_plan_loaded()
    return d


def _state(task_id, status, output=None, error=None):
    return ChatTaskState(
        task_id=task_id,
        agent_id="writer",
        goal="g",
        status=status,
        output=output,
        error=error,
    )


def _drain(queue):
    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


@pytest.mark.asyncio()
async def test_deterministic_gate_short_circuits_reviewer(tmp_path, monkeypatch):
    d = _mk_dispatcher(tmp_path, monkeypatch)
    review_mock = AsyncMock(
        return_value={
            "verdict": "pass",
            "block": "",
            "assertion_count": 1,
            "assertions": [],
        }
    )
    with patch.object(d, "_run_review", review_mock):
        out = await d._run_plan_verification(
            [_state("t1", "failed", error="boom")], "聚合结果"
        )
    review_mock.assert_not_awaited()
    assert "确定性门禁" in out
    assert "[t1] failed: boom" in out
    events = _drain(d.entry_queue)
    assert any(evt.get("state") == "task_review" for evt in events)
    verify_events = [evt for evt in events if evt.get("state") == "plan_updated"]
    assert verify_events
    verification = verify_events[-1]["verification"]
    assert verification["status"] == "FAIL"
    assert verification["reason"] == "tasks_failed"
    assert verification["gate"] == "deterministic"
    # 计划级验证记录落库
    raw = json.loads(d._orch_run_repo.get(d.run_id).plan_json)
    assert raw["verification"]["reason"] == "tasks_failed"


@pytest.mark.asyncio()
async def test_deterministic_gate_no_deliverables(tmp_path, monkeypatch):
    d = _mk_dispatcher(tmp_path, monkeypatch)
    review_mock = AsyncMock()
    with patch.object(d, "_run_review", review_mock):
        out = await d._run_plan_verification(
            [_state("t1", "done", output="  "), _state("t2", "done", output=None)],
            "聚合",
        )
    review_mock.assert_not_awaited()
    assert "no_deliverables" in out


@pytest.mark.asyncio()
async def test_reviewer_fallback_still_runs(tmp_path, monkeypatch):
    d = _mk_dispatcher(tmp_path, monkeypatch)
    fake_review = AsyncMock(
        return_value={
            "verdict": "pass",
            "block": "\n\n## 复核结果（reviewer）\n- verdict: pass",
            "assertion_count": 2,
            "assertions": [],
        }
    )
    with patch.object(d, "_run_review", fake_review):
        out = await d._run_plan_verification(
            [_state("t1", "done", output="有效产出")], "聚合"
        )
    fake_review.assert_awaited_once()
    assert out.endswith("verdict: pass")
    events = _drain(d.entry_queue)
    verify_events = [evt for evt in events if evt.get("state") == "plan_updated"]
    assert verify_events
    verification = verify_events[-1]["verification"]
    assert verification["status"] == "PASS"
    assert "gate" not in verification


def test_freeze_approved_plan_writes_once(tmp_path, monkeypatch):
    d = _mk_dispatcher(tmp_path, monkeypatch)
    d._freeze_approved_plan()
    raw = json.loads(d._orch_run_repo.get(d.run_id).plan_json)
    approved = raw["approved_plan"]
    assert approved["digest"]
    assert approved["frozen_at"] > 0
    assert approved["tasks"][0]["goal"] == "G1"

    # 后续计划变更后再调用 → 冻结快照不覆写（审计基线）
    run = d._orch_run_repo.get(d.run_id)
    changed = json.loads(run.plan_json)
    changed["tasks"][0]["goal"] = "改过"
    run.plan_json = json.dumps(changed, ensure_ascii=False)
    d._orch_run_repo.upsert(run)
    d._freeze_approved_plan()
    again = json.loads(d._orch_run_repo.get(d.run_id).plan_json)
    assert again["approved_plan"]["tasks"][0]["goal"] == "G1"
