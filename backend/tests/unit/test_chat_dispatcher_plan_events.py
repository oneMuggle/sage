"""计划演进事件（run.plan.updated / chat plan_updated）测试（编排闭环 M13）。"""

from __future__ import annotations

import asyncio
import json

import pytest

from backend.data import database as db_mod
from backend.orchestration.chat_dispatcher import ChatDispatcher


class _FakeHub:
    def __init__(self):
        self.events = []

    async def publish(self, event):
        self.events.append(event)


def _mk_dispatcher(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    monkeypatch.setenv("SAGE_DB_PATH", str(db))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()
    hub = _FakeHub()
    d = ChatDispatcher(
        stream_id="s1",
        entry_queue=asyncio.Queue(),
        run_id="orch-test",
        event_hub=hub,
    )
    d.init_orch_run(
        session_id="s-1",
        plan_json=json.dumps(
            {"tasks": [{"task_id": "t1", "agent_id": "writer", "goal": "G1"}]},
            ensure_ascii=False,
        ),
    )
    d._ensure_plan_loaded()
    return d, hub


@pytest.mark.asyncio()
async def test_update_pending_task_emits_plan_updated(tmp_path, monkeypatch):
    d, hub = _mk_dispatcher(tmp_path, monkeypatch)
    out = d.update_pending_task("t1", goal="G1-new")
    assert out["success"] is True
    evt = d.entry_queue.get_nowait()
    assert evt["state"] == "plan_updated"
    # 2026-12-08：初始计划占 revision 1，首个 LLM 修订为 2（与修订表对齐）。
    assert evt["revision"] == 2
    assert evt["plan_change"]["action"] == "update"
    assert evt["plan"][0]["goal"] == "G1-new"
    await asyncio.sleep(0)  # 让 canonical 发布协程跑起来
    assert hub.events
    assert hub.events[-1].event_type == "run.plan.updated"
    assert hub.events[-1].payload["revision"] == 2


@pytest.mark.asyncio()
async def test_add_task_to_plan_emits_add_event(tmp_path, monkeypatch):
    d, _hub = _mk_dispatcher(tmp_path, monkeypatch)
    out = d.add_task_to_plan("t2", goal="G2", agent_id="coder", depends_on=["t1"])
    assert out["success"] is True
    evt = d.entry_queue.get_nowait()
    assert evt["plan_change"]["action"] == "add"
    assert any(item["task_id"] == "t2" for item in evt["plan"])


@pytest.mark.asyncio()
async def test_cancel_pending_task_emits_cancel_event(tmp_path, monkeypatch):
    d, _hub = _mk_dispatcher(tmp_path, monkeypatch)
    out = d.cancel_pending_task("t1", reason="不再需要")
    assert out["success"] is True
    # 第一条是取消任务的状态事件，第二条是计划演进事件。
    events = []
    while not d.entry_queue.empty():
        events.append(d.entry_queue.get_nowait())
    plan_events = [e for e in events if e.get("state") == "plan_updated"]
    assert plan_events
    assert plan_events[-1]["plan_change"]["action"] == "cancel"


@pytest.mark.asyncio()
async def test_revision_persisted_round_trip(tmp_path, monkeypatch):
    d, _hub = _mk_dispatcher(tmp_path, monkeypatch)
    d.update_pending_task("t1", goal="G1-new")
    raw = json.loads(d._orch_run_repo.get(d.run_id).plan_json)
    # 初始计划已占 revision 1 → 首个 LLM 修订为 2。
    assert raw["revision"] == 2


@pytest.mark.asyncio()
async def test_review_verification_written_to_plan(tmp_path, monkeypatch):
    """C5（2026-12-05）：reviewer 验证三态写入 plan_json + 事件 + 修订。"""
    from backend.orchestration.plan_revisions import list_plan_revisions

    d, _hub = _mk_dispatcher(tmp_path, monkeypatch)
    verification = {
        "status": "PARTIAL",
        "verdict": "fail",
        "assertion_count": 1,
        "evidence": ["e1"],
        "at": 1,
    }

    d._record_plan_verification(verification)

    raw = json.loads(d._orch_run_repo.get(d.run_id).plan_json)
    assert raw["verification"]["status"] == "PARTIAL"
    revisions = list_plan_revisions(d.run_id)
    assert revisions[-1]["reason"] == "verify:PARTIAL"
    events = []
    while not d.entry_queue.empty():
        events.append(d.entry_queue.get_nowait())
    plan_events = [e for e in events if e.get("state") == "plan_updated"]
    assert plan_events
    assert plan_events[-1]["verification"]["status"] == "PARTIAL"


@pytest.mark.asyncio()
async def test_failed_task_writes_plan_failure(tmp_path, monkeypatch):
    """C4（2026-12-05）：失败回写 plan_json.failure + 修订历史（幂等）。"""
    from backend.orchestration.chat_dispatcher import ChatTaskState
    from backend.orchestration.plan_revisions import list_plan_revisions

    d, _hub = _mk_dispatcher(tmp_path, monkeypatch)
    state = ChatTaskState(task_id="t1", agent_id="writer", goal="G1")
    state.status = "failed"
    state.error = "boom"

    d._record_plan_failure(state)

    raw = json.loads(d._orch_run_repo.get(d.run_id).plan_json)
    assert raw["tasks"][0]["execution_status"] == "failed"
    assert raw["tasks"][0]["failure"]["error"] == "boom"
    revisions = list_plan_revisions(d.run_id)
    assert revisions[-1]["reason"] == "llm_failure:t1"

    # 同错误重复触发 → 不重复写修订
    before = len(revisions)
    d._record_plan_failure(state)
    assert len(list_plan_revisions(d.run_id)) == before


@pytest.mark.asyncio()
async def test_successful_task_does_not_write_plan_failure(tmp_path, monkeypatch):
    from backend.orchestration.chat_dispatcher import ChatTaskState

    d, _hub = _mk_dispatcher(tmp_path, monkeypatch)
    state = ChatTaskState(task_id="t1", agent_id="writer", goal="G1")
    state.status = "done"

    d._record_plan_failure(state)

    raw = json.loads(d._orch_run_repo.get(d.run_id).plan_json)
    assert "failure" not in raw["tasks"][0]


@pytest.mark.asyncio()
async def test_llm_revisions_persisted_to_revision_table(tmp_path, monkeypatch):
    """2026-12-05：运行中 LLM 修订必须写 orch_plan_revisions（此前只回写 plan_json）。"""
    from backend.orchestration.plan_revisions import list_plan_revisions

    d, _hub = _mk_dispatcher(tmp_path, monkeypatch)
    assert d.update_pending_task("t1", goal="G1-new")["success"] is True
    assert (
        d.add_task_to_plan("t2", goal="G2", agent_id="coder", depends_on=["t1"])[
            "success"
        ]
        is True
    )
    assert d.cancel_pending_task("t2", reason="不需要了")["success"] is True

    revisions = list_plan_revisions(d.run_id)
    # 2026-12-08：init_orch_run 现在先写 revision 1（初始计划），
    # 三个 LLM 修订顺延为 2/3/4。
    assert [r["revision"] for r in revisions] == [1, 2, 3, 4]
    assert [r["reason"] for r in revisions] == [
        "initial",
        "llm_update:t1",
        "llm_add:t2",
        "llm_cancel:t2",
    ]
    assert {t["task_id"] for t in revisions[-1]["plan"]["tasks"]} == {"t1", "t2"}
