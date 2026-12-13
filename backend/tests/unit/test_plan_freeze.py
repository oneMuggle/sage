"""批准计划冻结 + 压缩块单测（P1-6，2026-12-11）。"""
import json

from backend.orchestration.plan_freeze import (
    COMPACT_PLAN_GOAL_CHARS,
    MAX_FROZEN_PLAN_BYTES,
    build_compacted_plan_block,
    canonical_plan_digest,
    freeze_approved_plan,
)


def _tasks():
    return [
        {"task_id": "t1", "agent_id": "coder", "goal": "改后端", "depends_on": []},
        {"task_id": "t2", "agent_id": "writer", "goal": "写文档", "depends_on": ["t1"]},
    ]


def test_canonical_digest_is_key_order_independent():
    left = [{"task_id": "t1", "goal": "g", "depends_on": []}]
    right = [{"depends_on": [], "goal": "g", "task_id": "t1"}]
    digest = canonical_plan_digest(left)
    assert digest == canonical_plan_digest(right)
    assert len(digest) == 16
    assert all(ch in "0123456789abcdef" for ch in digest)


def test_freeze_snapshot_shape():
    plan_json = json.dumps({"tasks": _tasks(), "revision": 3}, ensure_ascii=False)
    snapshot = freeze_approved_plan(plan_json, frozen_at_ms=1700000000000)
    assert snapshot is not None
    assert [t["task_id"] for t in snapshot["tasks"]] == ["t1", "t2"]
    assert snapshot["digest"] == canonical_plan_digest(_tasks())
    assert snapshot["frozen_at"] == 1700000000000
    assert snapshot["revision"] == 3


def test_freeze_fail_open_for_bad_inputs():
    assert freeze_approved_plan(None, 1) is None
    assert freeze_approved_plan("", 1) is None
    assert freeze_approved_plan("not json", 1) is None
    assert freeze_approved_plan('"scalar"', 1) is None
    assert freeze_approved_plan(json.dumps({"tasks": []}), 1) is None
    assert freeze_approved_plan(json.dumps({"tasks": [{"goal": "no id"}]}), 1) is None


def test_freeze_rejects_oversized_snapshot():
    huge = [
        {
            "task_id": f"t{i}",
            "goal": "x" * 60000,
            "depends_on": [],
        }
        for i in range(10)
    ]
    plan_json = json.dumps({"tasks": huge})
    assert len(plan_json.encode("utf-8")) > MAX_FROZEN_PLAN_BYTES
    assert freeze_approved_plan(plan_json, 1) is None


def test_compacted_block_truncates_and_keeps_deps():
    long_goal = "很长的目标 " * 100
    tasks = [
        {"task_id": "t1", "agent_id": "coder", "goal": long_goal, "depends_on": []},
        {
            "task_id": "t2",
            "agent_id": "writer",
            "goal": "写文档",
            "depends_on": ["t1"],
        },
    ]
    block = build_compacted_plan_block(tasks)
    lines = block.splitlines()
    assert lines[0].startswith("- 1. [coder] t1: ")
    assert lines[0].endswith("…")
    goal_part = lines[0].split(": ", 1)[1]
    assert len(goal_part.rstrip("…")) <= COMPACT_PLAN_GOAL_CHARS
    assert lines[1] == "- 2. [writer] t2: 写文档（依赖 t1）"


def test_compacted_block_collapses_whitespace_and_skips_bad_items():
    tasks = [
        {"task_id": "t1", "goal": "a\n\nb   c", "depends_on": []},
        "not-a-dict",
    ]
    block = build_compacted_plan_block(tasks)
    assert block == "- 1. [primary] t1: a b c"
