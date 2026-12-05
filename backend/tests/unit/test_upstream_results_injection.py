"""C1（2026-12-05）：上游任务输出注入下游 prompt。

覆盖 dispatcher 的依赖结果收集、失败摘要、无依赖不注入、截断，以及
SubagentRunner 的 prompt 前置 helper。
"""

from __future__ import annotations

import asyncio

from backend.orchestration.chat_dispatcher import (
    UPSTREAM_ITEM_MAX_CHARS,
    UPSTREAM_TOTAL_MAX_CHARS,
    ChatDispatcher,
    ChatTaskState,
)
from backend.orchestration.subagent_runner import _with_upstream_results


def _dispatcher() -> ChatDispatcher:
    dispatcher = ChatDispatcher(
        stream_id="s1", entry_queue=asyncio.Queue(), run_id="orch-up"
    )
    dispatcher._plan_by_id = {
        "t1": {"task_id": "t1", "agent_id": "a", "goal": "g1", "depends_on": []},
        "t2": {
            "task_id": "t2",
            "agent_id": "b",
            "goal": "g2",
            "depends_on": ["t1", "t3"],
        },
    }
    dispatcher._plan_loaded = True
    return dispatcher


def test_includes_dependency_output():
    dispatcher = _dispatcher()
    dispatcher._states = {
        "t1": ChatTaskState(
            task_id="t1", agent_id="a", goal="g1", status="done", output="RESULT-A"
        )
    }

    block = dispatcher._upstream_results_block("t2")

    assert "RESULT-A" in block
    assert "t1" in block


def test_failed_dependency_uses_error_summary():
    dispatcher = _dispatcher()
    dispatcher._states = {
        "t1": ChatTaskState(
            task_id="t1", agent_id="a", goal="g1", status="failed", error="boom"
        )
    }

    block = dispatcher._upstream_results_block("t2")

    assert "[失败]" in block
    assert "boom" in block
    assert "RESULT" not in block


def test_no_dependencies_returns_empty():
    dispatcher = _dispatcher()
    dispatcher._states = {
        "t1": ChatTaskState(
            task_id="t1", agent_id="a", goal="g1", status="done", output="RESULT-A"
        )
    }

    assert dispatcher._upstream_results_block("t1") == ""


def test_ignores_unrelated_completed_states():
    dispatcher = _dispatcher()
    dispatcher._states = {
        "t9": ChatTaskState(
            task_id="t9", agent_id="z", goal="gz", status="done", output="UNRELATED"
        )
    }

    assert dispatcher._upstream_results_block("t2") == ""


def test_truncates_per_item_and_total():
    dispatcher = _dispatcher()
    dispatcher._plan_by_id["t2"]["depends_on"] = ["t1", "t3", "t4"]
    dispatcher._states = {
        "t1": ChatTaskState(
            task_id="t1", agent_id="a", goal="g", status="done", output="A" * 5000
        ),
        "t3": ChatTaskState(
            task_id="t3", agent_id="a", goal="g", status="done", output="B" * 5000
        ),
        "t4": ChatTaskState(
            task_id="t4", agent_id="a", goal="g", status="done", output="C" * 5000
        ),
    }

    block = dispatcher._upstream_results_block("t2")

    assert len(block) <= UPSTREAM_TOTAL_MAX_CHARS
    assert "A" * UPSTREAM_ITEM_MAX_CHARS in block
    assert "A" * (UPSTREAM_ITEM_MAX_CHARS + 10) not in block


def test_with_upstream_results_prepends_block():
    class _Task:
        parameters = {"upstream_results": "UPSTREAM-BODY"}

    out = _with_upstream_results("original goal", _Task())

    assert out.startswith("【上游任务结果")
    assert "UPSTREAM-BODY" in out
    assert out.endswith("original goal")


def test_with_upstream_results_noop_without_key():
    class _Task:
        parameters = {}

    assert _with_upstream_results("original goal", _Task()) == "original goal"
