# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""M3 回归：dispatch_subagents 调用参数冲突 → 计划修订（不再静默丢弃）。"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from backend.orchestration.dispatch_override import (
    apply_dispatch_overrides,
    override_notice,
    publish_plan_overrides,
)

pytestmark = pytest.mark.unit


class _FakeDispatcher:
    def __init__(self) -> None:
        self.published: List[Dict[str, Any]] = []
        self.persisted: List[str] = []

    def _publish_plan_updated(self, change: Dict[str, Any]) -> None:
        self.published.append(change)

    def _persist_plan(self, reason: str) -> None:
        self.persisted.append(reason)


def test_apply_overrides_noop_when_args_match_plan():
    d = _FakeDispatcher()
    plan_item = {"task_id": "t1", "agent_id": "researcher", "goal": "计划目标"}
    agent_id, goal = apply_dispatch_overrides(
        plan_item, {"task_id": "t1", "agent_id": "researcher", "goal": "计划目标"}, d
    )
    assert (agent_id, goal) == ("researcher", "计划目标")
    assert plan_item == {"task_id": "t1", "agent_id": "researcher", "goal": "计划目标"}
    assert getattr(d, "_dispatch_override_pending", {}) == {}


def test_apply_overrides_records_and_writes_back():
    d = _FakeDispatcher()
    plan_item = {"task_id": "t1", "agent_id": "researcher", "goal": "被 scout 污染的目标"}
    agent_id, goal = apply_dispatch_overrides(
        plan_item, {"task_id": "t1", "agent_id": "coder", "goal": "用 bash 读取仓库"}, d
    )
    assert (agent_id, goal) == ("coder", "用 bash 读取仓库")
    assert plan_item["goal"] == "用 bash 读取仓库"
    assert plan_item["agent_id"] == "coder"
    assert d._dispatch_override_pending == {"t1": ["goal", "agent_id"]}


def test_apply_overrides_respects_explicitly_adjusted_plan():
    """显式编辑过的计划项（update_pending_task 等）保持计划权威。"""
    d = _FakeDispatcher()
    d._adjusted_plan_ids = {"t1"}  # type: ignore[attr-defined]
    plan_item = {"task_id": "t1", "agent_id": "writer", "goal": "人工编辑后的目标"}
    agent_id, goal = apply_dispatch_overrides(
        plan_item, {"task_id": "t1", "agent_id": "wrong", "goal": "陈旧参数"}, d
    )
    assert (agent_id, goal) == ("writer", "人工编辑后的目标")
    assert plan_item["goal"] == "人工编辑后的目标"
    assert getattr(d, "_dispatch_override_pending", {}) == {}


def test_publish_overrides_emits_event_persists_and_builds_notice():
    d = _FakeDispatcher()
    apply_dispatch_overrides(
        {"task_id": "t1", "agent_id": "researcher", "goal": "old"},
        {"task_id": "t1", "goal": "new"},
        d,
    )
    publish_plan_overrides(d)
    assert d.published == [{"action": "override", "overrides": {"t1": ["goal"]}}]
    assert d.persisted == ["dispatch_override"]
    assert "计划已按 dispatch 调用参数修订" in d._dispatch_override_notice
    assert "t1（goal）" in d._dispatch_override_notice
    # 待发布累积被消费清零（再次 publish 无副作用）
    publish_plan_overrides(d)
    assert len(d.published) == 1


def test_publish_overrides_noop_without_pending():
    d = _FakeDispatcher()
    publish_plan_overrides(d)
    assert d.published == []
    assert d.persisted == []


def test_override_notice_empty_for_no_overrides():
    assert override_notice({}) == ""
    assert "t2（goal/agent_id）" in override_notice({"t2": ["goal", "agent_id"]})
