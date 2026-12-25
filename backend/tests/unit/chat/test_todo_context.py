"""P2-K：todo 清单注入与收尾闸门提醒（backend.chat.todo_context）。"""

from __future__ import annotations

import pytest

from backend.chat import todo_context as tc
from backend.tools import todo_state

pytestmark = pytest.mark.unit


def _todos():
    return [
        {"content": "分析代码", "status": "in_progress"},
        {"content": "写测试", "status": "pending"},
        {"content": "已完成项", "status": "completed"},
    ]


def test_build_todo_block_filters_completed_and_marks_in_progress():
    block = tc.build_todo_block(_todos())
    assert block is not None
    assert block.startswith("<current-todos>")
    assert "- [ ] 分析代码（进行中）" in block
    assert "- [ ] 写测试" in block
    assert "已完成项" not in block
    assert "仍有 2 项未完成" in block
    assert "收尾前请完成上述项" in block
    assert block.rstrip().endswith("</current-todos>")


def test_build_todo_block_none_when_no_open_items():
    assert tc.build_todo_block([]) is None
    assert tc.build_todo_block([{"content": "x", "status": "completed"}]) is None
    assert tc.build_todo_block(None) is None


def test_build_todo_block_caps_items_and_announces_remainder():
    todos = [{"content": f"任务 {i}", "status": "pending"} for i in range(25)]
    block = tc.build_todo_block(todos)
    assert block is not None
    assert block.count("- [ ] ") == tc.MAX_INJECTED_ITEMS
    assert "另有 5 项未列出" in block


def test_build_todo_block_respects_char_cap():
    todos = [{"content": "很长的任务内容" * 40, "status": "pending"} for _ in range(20)]
    block = tc.build_todo_block(todos)
    assert block is not None
    assert len(block) <= tc.MAX_BLOCK_CHARS


def test_open_todo_items_ignores_malformed_entries():
    items = tc.open_todo_items(
        [
            "not-a-dict",
            {"content": "", "status": "pending"},
            {"content": "ok", "status": "pending"},
        ]
    )
    assert len(items) == 1
    assert items[0]["content"] == "ok"


def test_build_todo_context_reads_session_store():
    todo_state.get_todo_store().replace("p2k-s1", _todos())
    block = tc.build_todo_context("p2k-s1")
    assert block is not None
    assert "写测试" in block


def test_build_todo_context_env_off(monkeypatch):
    todo_state.get_todo_store().replace("p2k-s2", _todos())
    monkeypatch.setenv("SAGE_TODO_CONTEXT", "0")
    assert tc.build_todo_context("p2k-s2") is None
    monkeypatch.setenv("SAGE_TODO_CONTEXT", "1")
    assert tc.build_todo_context("p2k-s2") is not None


def test_build_todo_context_fails_open(monkeypatch):
    def _boom(*_a, **_k):
        raise RuntimeError("store down")

    monkeypatch.setattr(todo_state, "get_todo_store", _boom)
    assert tc.build_todo_context("p2k-s3") is None


def test_build_todo_gate_reminder_lists_open_items():
    todo_state.get_todo_store().replace("p2k-s4", _todos())
    reminder = tc.build_todo_gate_reminder("p2k-s4")
    assert reminder is not None
    assert "完成声明检查" in reminder
    assert "- [ ] 写测试" in reminder
    assert "已完成项" not in reminder


def test_build_todo_gate_reminder_none_when_all_done_or_env_off(monkeypatch):
    todo_state.get_todo_store().replace(
        "p2k-s5", [{"content": "x", "status": "completed"}]
    )
    assert tc.build_todo_gate_reminder("p2k-s5") is None
    todo_state.get_todo_store().replace(
        "p2k-s6", [{"content": "y", "status": "pending"}]
    )
    monkeypatch.setenv("SAGE_TODO_GATE", "0")
    assert tc.build_todo_gate_reminder("p2k-s6") is None


def test_gate_reminder_caps_items():
    todos = [{"content": f"任务 {i}", "status": "pending"} for i in range(15)]
    todo_state.get_todo_store().replace("p2k-s7", todos)
    reminder = tc.build_todo_gate_reminder("p2k-s7")
    assert reminder is not None
    assert reminder.count("- [ ] ") == tc.MAX_GATE_ITEMS
    assert "另有 5 项未列出" in reminder


# ---------------------------------------------------------------------------
# P2（2026-12-18）：depends_on 阻塞标注
# ---------------------------------------------------------------------------


def test_build_todo_block_marks_blocked_items():
    block = tc.build_todo_block(
        [
            {"content": "调研", "status": "completed"},
            {"content": "实现", "status": "in_progress"},
            {"content": "测试", "status": "pending", "depends_on": ["实现"]},
        ]
    )
    assert block is not None
    assert "- [ ] 测试（被阻塞：等待「实现」完成）" in block
    assert "- [ ] 实现（进行中）" in block


def test_build_todo_block_no_blocked_marker_when_dep_completed():
    block = tc.build_todo_block(
        [
            {"content": "调研", "status": "completed"},
            {"content": "测试", "status": "pending", "depends_on": ["调研"]},
        ]
    )
    assert block is not None
    assert "被阻塞" not in block


def test_build_todo_gate_reminder_marks_blocked_items():
    todo_state.get_todo_store().replace(
        "p2-blocked-s1",
        [
            {"content": "实现", "status": "in_progress"},
            {"content": "测试", "status": "pending", "depends_on": ["实现"]},
        ],
    )
    reminder = tc.build_todo_gate_reminder("p2-blocked-s1")
    assert reminder is not None
    assert "- [ ] 测试（被阻塞：等待「实现」完成）" in reminder
<<<<<<< HEAD
=======


# ---------------------------------------------------------------------------
# M7（2026-12-25 第二轮）：已完成 todo 摘要块
# ---------------------------------------------------------------------------


def test_completed_block_lists_completed_items():
    block = tc.build_completed_block(
        [
            {"content": "校对第一章", "status": "completed"},
            {"content": "校对第二章", "status": "completed"},
            {"content": "排版", "status": "pending"},
        ]
    )
    assert block is not None
    assert block.startswith("<completed-todos>")
    assert "已完成 2 项待办" in block
    assert "校对第一章；校对第二章" in block
    assert "排版" not in block
    assert "继续" in block
    assert block.rstrip().endswith("</completed-todos>")


def test_completed_block_none_when_no_completed_items():
    assert tc.build_completed_block([]) is None
    assert tc.build_completed_block(None) is None
    assert (
        tc.build_completed_block([{"content": "x", "status": "pending"}]) is None
    )


def test_completed_block_caps_items_and_len():
    todos = [
        {"content": f"完成项 {i}", "status": "completed"} for i in range(12)
    ]
    block = tc.build_completed_block(todos)
    assert block is not None
    assert "已完成 12 项待办（按完成顺序，列最近 8 项）" in block
    assert "完成项 0" not in block
    assert "完成项 11" in block
    assert len(block) <= tc.MAX_BLOCK_CHARS


def test_build_todo_context_includes_completed_when_all_done():
    todo_state.get_todo_store().replace(
        "m7-all-done",
        [
            {"content": "步骤 A", "status": "completed"},
            {"content": "步骤 B", "status": "completed"},
        ],
    )
    block = tc.build_todo_context("m7-all-done")
    assert block is not None
    assert "<completed-todos>" in block
    assert "<current-todos>" not in block
    assert "步骤 A" in block


def test_build_todo_context_combines_open_and_completed():
    todo_state.get_todo_store().replace(
        "m7-mixed",
        [
            {"content": "已完成步骤", "status": "completed"},
            {"content": "待办步骤", "status": "pending"},
        ],
    )
    block = tc.build_todo_context("m7-mixed")
    assert block is not None
    assert "<current-todos>" in block
    assert "<completed-todos>" in block
    assert "待办步骤" in block
    assert "已完成步骤" in block
>>>>>>> origin/main
