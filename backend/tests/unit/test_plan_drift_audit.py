"""P2-W：计划漂移终态审计（plan_freeze / finalize / dispatcher 对账 / run detail）测试。"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.data.orch_run_repo import OrchRun, OrchRunRepository
from backend.orchestration.chat_dispatcher import ChatDispatcher
from backend.orchestration.orch_settings import OrchSettings
from backend.orchestration.plan_freeze import (
    build_plan_drift,
    canonical_plan_digest,
    detect_plan_drift,
)

pytestmark = pytest.mark.unit


def _tasks():
    return [
        {"task_id": "t1", "agent_id": "coder", "goal": "改后端", "depends_on": []},
        {"task_id": "t2", "agent_id": "writer", "goal": "写文档", "depends_on": ["t1"]},
        {"task_id": "t3", "agent_id": "tester", "goal": "测试", "depends_on": ["t2"]},
    ]


def _approved(tasks=None, revision=1):
    tasks = _tasks() if tasks is None else tasks
    return {
        "tasks": tasks,
        "digest": canonical_plan_digest(tasks),
        "frozen_at": 1700000000000,
        "revision": revision,
    }


# ---- build_plan_drift / detect_plan_drift ------------------------------------


def test_build_plan_drift_same_plan_returns_none():
    tasks = _tasks()
    assert build_plan_drift(_approved(tasks), tasks, current_revision=2) is None


def test_build_plan_drift_requires_approved_digest():
    tasks = _tasks()
    assert build_plan_drift(None, tasks, 1) is None
    assert build_plan_drift({"tasks": tasks}, tasks, 1) is None


def test_detect_plan_drift_none_without_frozen_baseline():
    plan_json = json.dumps({"tasks": _tasks(), "revision": 2})
    assert detect_plan_drift(plan_json) is None
    assert detect_plan_drift(None) is None
    assert detect_plan_drift("not json") is None
    assert detect_plan_drift('"scalar"') is None


def test_detect_plan_drift_same_tasks_returns_none():
    tasks = _tasks()
    plan_json = json.dumps(
        {"tasks": tasks, "revision": 2, "approved_plan": _approved(tasks)}
    )
    assert detect_plan_drift(plan_json) is None


def test_detect_plan_drift_reports_added_removed_changed():
    approved_tasks = _tasks()
    current = [
        {"task_id": "t1", "agent_id": "coder", "goal": "改后端（修订）", "depends_on": []},
        {"task_id": "t3", "agent_id": "tester", "goal": "测试", "depends_on": ["t2"]},
        {"task_id": "t4", "agent_id": "writer", "goal": "补文档", "depends_on": []},
    ]
    plan_json = json.dumps(
        {
            "tasks": current,
            "revision": 5,
            "approved_plan": _approved(approved_tasks, revision=1),
        }
    )
    drift = detect_plan_drift(plan_json)
    assert drift is not None
    assert drift["drift"] is True
    assert drift["approved_digest"] == canonical_plan_digest(approved_tasks)
    assert drift["current_digest"] == canonical_plan_digest(current)
    assert drift["approved_revision"] == 1
    assert drift["current_revision"] == 5
    assert drift["added_task_ids"] == ["t4"]
    assert drift["removed_task_ids"] == ["t2"]
    assert drift["changed_task_ids"] == ["t1"]
    assert drift["drift_count"] == 3


# ---- _finalize_orch_run terminal audit ---------------------------------------


def _seed_run(run_id: str, plan_json: str) -> None:
    OrchRunRepository().upsert(
        OrchRun(
            run_id=run_id,
            session_id="sess-drift",
            status="running",
            created_at=int(time.time() * 1000),
            plan_json=plan_json,
        )
    )


@pytest.mark.asyncio()
async def test_finalize_publishes_plan_drift_event(monkeypatch):
    from backend.api import chat_stream_support as sup, orch_run_control

    approved_tasks = _tasks()
    current = [
        {"task_id": "t1", "agent_id": "coder", "goal": "改后端（修订）", "depends_on": []},
        {"task_id": "t2", "agent_id": "writer", "goal": "写文档", "depends_on": ["t1"]},
    ]
    _seed_run(
        "orch-drift-finalize",
        json.dumps(
            {
                "tasks": current,
                "revision": 3,
                "approved_plan": _approved(approved_tasks),
            }
        ),
    )
    published = []

    class _Hub:
        async def publish(self, event):
            published.append(event)

    monkeypatch.setattr(orch_run_control, "get_event_hub", lambda: _Hub())
    sup._finalize_orch_run("orch-drift-finalize", "completed", "done")
    for _ in range(5):
        await asyncio.sleep(0)

    by_type = {e.event_type: e for e in published}
    assert "plan.drift" in by_type
    payload = by_type["plan.drift"].payload
    assert payload["terminal_status"] == "completed"
    assert payload["drift"] is True
    assert payload["changed_task_ids"] == ["t1"]
    assert payload["removed_task_ids"] == ["t3"]
    assert payload["approved_digest"] == canonical_plan_digest(approved_tasks)


@pytest.mark.asyncio()
async def test_finalize_no_plan_drift_event_when_unchanged(monkeypatch):
    from backend.api import chat_stream_support as sup, orch_run_control

    tasks = _tasks()
    _seed_run(
        "orch-drift-clean",
        json.dumps({"tasks": tasks, "approved_plan": _approved(tasks)}),
    )
    published = []

    class _Hub:
        async def publish(self, event):
            published.append(event)

    monkeypatch.setattr(orch_run_control, "get_event_hub", lambda: _Hub())
    sup._finalize_orch_run("orch-drift-clean", "completed", "done")
    for _ in range(5):
        await asyncio.sleep(0)

    assert "plan.drift" not in [e.event_type for e in published]


# ---- ChatDispatcher reconciliation note --------------------------------------


def _dispatcher(run_id: str = "orch-recon-1") -> ChatDispatcher:
    return ChatDispatcher(
        stream_id="s-drift",
        entry_queue=asyncio.Queue(),
        run_id=run_id,
        settings=OrchSettings(
            prompt_cache_gate_enabled=False,
            max_retries=0,
            subagent_task_timeout_s=9,
        ),
    )


def _state(status: str):
    return SimpleNamespace(status=status)


def test_reconciliation_note_for_incomplete_plan_once_per_run():
    d = _dispatcher()
    tasks = _tasks()
    d._plan_by_id = {t["task_id"]: dict(t) for t in tasks}
    d._approved_plan_snapshot = _approved(tasks)
    d._approved_plan_digest = canonical_plan_digest(tasks)
    d._plan_revision = 1
    d._dispatched_plan_ids = {"t1", "t2", "t3"}
    d._states = {"t1": _state("done"), "t2": _state("failed"), "t3": _state("done")}

    out = d._maybe_append_plan_reconciliation("聚合结果")
    assert "[计划对账]" in out
    assert "未完成" in out
    assert "t2" in out

    # 每 run 至多一次（非递归）
    again = d._maybe_append_plan_reconciliation("聚合结果")
    assert again == "聚合结果"
    assert "[计划对账]" not in again


def test_reconciliation_note_for_plan_drift_even_when_all_done():
    d = _dispatcher("orch-recon-2")
    tasks = _tasks()
    d._plan_by_id = {t["task_id"]: dict(t) for t in tasks}
    d._approved_plan_snapshot = _approved(tasks)
    d._plan_revision = 2
    # 动态改计划（如 update_pending_task 改 goal）
    d._plan_by_id["t1"]["goal"] = "改后端（修订）"
    d._dispatched_plan_ids = {"t1", "t2", "t3"}
    d._states = {tid: _state("done") for tid in d._plan_by_id}

    out = d._maybe_append_plan_reconciliation("聚合结果")
    assert "[计划对账]" in out
    assert "漂移" in out
    assert "t1" in out
    assert "未完成" not in out


def test_reconciliation_no_note_when_plan_partial_and_no_drift():
    d = _dispatcher("orch-recon-3")
    tasks = _tasks()
    d._plan_by_id = {t["task_id"]: dict(t) for t in tasks}
    d._approved_plan_snapshot = _approved(tasks)
    d._dispatched_plan_ids = {"t1"}  # 仅派发一部分，计划尚未覆盖
    d._states = {"t1": _state("done")}

    out = d._maybe_append_plan_reconciliation("聚合结果")
    assert out == "聚合结果"


@pytest.mark.asyncio()
async def test_dispatch_appends_reconciliation_note_when_plan_incomplete():
    """端到端：任务失败导致计划未完成 → dispatch 聚合返回追加一次对账提示。"""
    from contextlib import ExitStack

    approved_tasks = [
        {"task_id": "t1", "agent_id": "primary", "goal": "任务1"},
        {"task_id": "t2", "agent_id": "primary", "goal": "任务2"},
    ]
    _seed_run(
        "orch-recon-e2e",
        json.dumps({"tasks": approved_tasks, "approved_plan": _approved(approved_tasks)}),
    )

    class _FakeAgent:
        async def run_loop(self, messages, max_iterations=None, llm_config=None):
            from backend.core.legacy.agent_state import AgentEvent, AgentState

            goal = messages[-1]["content"] if messages else ""
            if "任务2" in goal:
                raise RuntimeError("boom")
            yield AgentEvent(state=AgentState.DONE, content="ok")

    d = _dispatcher("orch-recon-e2e")
    stack = ExitStack()
    stack.enter_context(
        patch(
            "backend.orchestration.subagent_runner.get_enabled_agent",
            return_value={"system_prompt": "x", "tools": []},
        )
    )
    stack.enter_context(
        patch(
            "backend.orchestration.subagent_runner.SageAgent",
            return_value=_FakeAgent(),
        )
    )
    with stack:
        aggregated = await d.dispatch(
            [
                {"task_id": "t1", "agent_id": "primary", "goal": "任务1"},
                {"task_id": "t2", "agent_id": "primary", "goal": "任务2"},
            ]
        )

    assert "[计划对账]" in aggregated
    assert "t2" in aggregated


# ---- OrchRunDetail.plan_drift ------------------------------------------------


def test_run_detail_exposes_plan_drift():
    from backend.api.orch_routes import _run_detail

    approved_tasks = _tasks()
    current = [dict(t, goal="changed") if t["task_id"] == "t1" else t for t in approved_tasks]
    run = OrchRun(
        run_id="orch-detail-drift",
        session_id="sess-drift",
        status="completed",
        created_at=int(time.time() * 1000),
        plan_json=json.dumps(
            {
                "tasks": current,
                "revision": 2,
                "approved_plan": _approved(approved_tasks),
            }
        ),
    )
    OrchRunRepository().upsert(run)
    detail = _run_detail(run)
    assert detail.plan_drift is not None
    assert detail.plan_drift["changed_task_ids"] == ["t1"]
