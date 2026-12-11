"""编排计划块渲染单测（P1-6：压缩重注入 + 冻结约束）。"""
from backend.api.orch_plan_block import (
    COMPACT_PLAN_BLOCK_CHARS,
    build_orch_plan_block,
)


def test_short_plan_full_rendering_with_freeze_directive():
    block = build_orch_plan_block(
        [{"task_id": "t1", "agent_id": "coder", "goal": "实现功能"}]
    )
    assert "- 1. [coder] t1: 实现功能" in block
    assert "已获批准并冻结" in block
    assert "压缩展示" not in block


def test_long_plan_uses_compacted_rendering():
    tasks = [
        {
            "task_id": f"t{i}",
            "agent_id": "coder",
            "goal": "很长的目标描述" * 100,
            "depends_on": [],
        }
        for i in range(10)
    ]
    full_len = len(
        "\n".join(f"- {i}. [coder] {t['goal']}" for i, t in enumerate(tasks, 1))
    )
    assert full_len > COMPACT_PLAN_BLOCK_CHARS
    block = build_orch_plan_block(tasks)
    assert "计划较长已压缩展示" in block
    assert "t1:" in block
    # 原始长目标不再逐字出现
    assert "很长的目标描述" * 100 not in block
