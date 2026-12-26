# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""M7 回归：任务结算状态机（report failed / 空产出 / schema 校验 → 任务 failed + 级联）。

f62999e2 实测：t1–t7 子代理 report 状态 failed/partial，但任务全部 done，
级联与失败重规划未触发。修复后 report(failed) 必须使任务 failed 并触发下游级联。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from backend.orchestration.task_settlement import (
    apply_task_settlement,
    latest_report_status,
)

pytestmark = pytest.mark.unit


def _state(**kwargs):
    base = {
        "status": "running",
        "output": None,
        "error": None,
        "reports": None,
        "output_schema": None,
    }
    base.update(kwargs)
    return SimpleNamespace(**base)


def test_report_failed_marks_task_failed():
    state = _state(
        reports=[{"status": "failed", "summary": "仓库读取被拦截，未能核实"}]
    )
    apply_task_settlement(state, "未能核实（无任何第一手证据）")
    assert state.status == "failed"
    assert state.error.startswith("subagent_reported_failed:")
    assert "未能核实" in state.error
    assert latest_report_status(state) == "failed"


def test_partial_report_keeps_done():
    state = _state(reports=[{"status": "partial", "summary": "部分完成"}])
    apply_task_settlement(state, "结论正文")
    assert state.status == "done"
    assert state.error is None


def test_empty_output_marks_no_output_failed():
    for content in (None, "", "   ", "(empty)", "(no output)", "无输出"):
        state = _state()
        apply_task_settlement(state, content)
        assert state.status == "failed"
        assert state.error.startswith("subagent_no_output:")


def test_output_schema_validation():
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
    }
    ok = _state(output_schema=schema)
    apply_task_settlement(ok, '```json\n{"answer": "42"}\n```')
    assert ok.status == "done"

    bad = _state(output_schema=schema)
    apply_task_settlement(bad, '{"wrong_field": 1}')
    assert bad.status == "failed"
    assert bad.error.startswith("subagent_output_schema_invalid:")

    not_json = _state(output_schema=schema)
    apply_task_settlement(not_json, "这不是 JSON")
    assert not_json.status == "failed"
    assert "不是合法 JSON" in not_json.error


def test_plain_content_done_without_reports():
    state = _state()
    apply_task_settlement(state, "正常分析结论")
    assert state.status == "done"
    assert state.output == "正常分析结论"
    assert state.error is None


def _mk_dispatcher(tmp_path, monkeypatch, tasks):
    from backend.data import database as db_mod
    from backend.orchestration.chat_dispatcher import ChatDispatcher

    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "settle.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()
    d = ChatDispatcher(
        stream_id="s1",
        entry_queue=asyncio.Queue(),
        run_id="orch-settle-test",
    )
    d.init_orch_run(
        session_id="s-settle",
        plan_json=json.dumps({"tasks": tasks}, ensure_ascii=False),
    )
    return d


@pytest.mark.asyncio()
async def test_dispatch_report_failed_cascades_to_downstream(tmp_path, monkeypatch):
    """f62999e2 核心回归：t1 report failed → t1 failed → t2 级联 blocked。"""
    tasks = [
        {"task_id": "t1", "agent_id": "researcher", "goal": "g1"},
        {
            "task_id": "t2",
            "agent_id": "researcher",
            "goal": "g2",
            "depends_on": ["t1"],
        },
    ]
    d = _mk_dispatcher(tmp_path, monkeypatch, tasks)
    ran = []

    async def fake_run(state):
        ran.append(state.task_id)
        if state.task_id == "t1":
            state.reports = [
                {"status": "failed", "summary": "仓库读取被拦截，未能核实"}
            ]
            return "未能核实（无任何第一手证据）"
        return "t2 不应被执行"

    d._run_subagent = fake_run
    await d.dispatch(
        [
            {"task_id": "t1", "agent_id": "researcher", "goal": "g1"},
            {"task_id": "t2", "agent_id": "researcher", "goal": "g2"},
        ]
    )
    assert d._states["t1"].status == "failed"
    assert d._states["t1"].error.startswith("subagent_reported_failed:")
    # 级联：t2 未执行且标 failed（blocked_by_failed:t1）
    assert d._states["t2"].status == "failed"
    assert "t1" in (d._states["t2"].error or "")
    assert ran == ["t1"]
