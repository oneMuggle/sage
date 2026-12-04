"""TEC v2 G4：notification_outbox 幂等 push + kind 过滤单元测试。

覆盖：
- ``_make_outbox_id`` 确定性（相同 kind+ref_id → 相同 id）
- ``push_notification`` 用 ``INSERT OR REPLACE`` 实现幂等覆盖（同 ref 多次 push 只占一行）
- 不同 ref_id 各自独立成行
- 未知 kind 被白名单拒绝（防御性校验）
- ``drain_outbox(kind=...)`` 按 kind 过滤
- ``pending_count(kind=...)`` / ``pending_counts_by_kind()`` 计数正确
- ``push_scheduled_notification`` / ``push_off_peak_notification`` 走真实 push 路径

实现说明：
- 用内存 SQLite + 真实 ``notification_outbox`` 表（与
  ``test_goal_service_notifications.py`` 同款 fixture），覆盖 outbox 模块的
  ``get_database``。
- 用 ``contextlib.ExitStack`` 而非括号化 ``with (...)``：括号化 with 是
  Python 3.10+ 语法，本文件要 cherry-pick 到 release/win7（py3.8）。
"""

import ast
import sqlite3
from unittest.mock import patch

import pytest

from backend.services import notification_outbox
from backend.services.notification_outbox import (
    SUPPORTED_KINDS,
    _make_outbox_id,
    drain_outbox,
    mark_delivered,
    pending_count,
    pending_counts_by_kind,
    push_notification,
    push_off_peak_notification,
    push_scheduled_notification,
)

pytestmark = pytest.mark.unit


class _FakeDB:
    """最小 DB 替身：提供 outbox 需要的 get_connection()。"""

    def __init__(self, conn):
        self._conn = conn

    def get_connection(self):
        return self._conn


@pytest.fixture()
def outbox_db():
    """内存 SQLite + 真实 notification_outbox 表（覆盖 outbox 模块的 get_database）。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE notification_outbox (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            delivered_at TEXT,
            attempts INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.commit()
    fake = _FakeDB(conn)
    with patch.object(notification_outbox, "get_database", return_value=fake):
        yield conn
    conn.close()


class TestOutboxIdDeterminism:
    """幂等键确定性。"""

    def test_same_kind_and_ref_produce_same_id(self):
        first = _make_outbox_id("off_peak_task", "abc")
        second = _make_outbox_id("off_peak_task", "abc")
        assert first == second
        assert first == "notif_off_peak_task_abc"

    def test_different_kind_produces_different_id(self):
        assert _make_outbox_id("goal", "abc") != _make_outbox_id(
            "off_peak_task", "abc"
        )

    def test_different_ref_produces_different_id(self):
        assert _make_outbox_id("goal", "abc") != _make_outbox_id("goal", "abd")

    def test_id_has_no_timestamp_suffix(self):
        """旧格式带 `_ts_hex4` 后缀 —— 新格式不得再有时戳尾巴（否则无法幂等）。"""
        outbox_id = _make_outbox_id("scheduled_task", "task-1")
        assert outbox_id == "notif_scheduled_task_task-1"


class TestPushIdempotency:
    """``INSERT OR REPLACE`` 幂等覆盖。"""

    def test_repeated_push_same_ref_keeps_single_row(self, outbox_db):
        for i in range(4):
            push_notification("off_peak_task", "ref-1", {"seq": i})

        rows = outbox_db.execute(
            "SELECT id FROM notification_outbox WHERE kind = ?", ("off_peak_task",)
        ).fetchall()
        assert len(rows) == 1
        assert rows[0]["id"] == "notif_off_peak_task_ref-1"

    def test_repeated_push_overwrites_payload(self, outbox_db):
        push_notification("off_peak_task", "ref-1", {"seq": 0})
        push_notification("off_peak_task", "ref-1", {"seq": 1})

        items = drain_outbox(kind="off_peak_task")
        assert len(items) == 1
        assert items[0]["seq"] == 1

    def test_distinct_refs_get_distinct_rows(self, outbox_db):
        push_notification("off_peak_task", "ref-1", {"seq": 0})
        push_notification("off_peak_task", "ref-2", {"seq": 0})

        items = drain_outbox(kind="off_peak_task")
        assert len(items) == 2
        assert sorted(i["outbox_id"] for i in items) == [
            "notif_off_peak_task_ref-1",
            "notif_off_peak_task_ref-2",
        ]

    def test_unknown_kind_is_rejected(self, outbox_db):
        push_notification("not_a_real_kind", "ref-1", {"a": 1})

        rows = outbox_db.execute("SELECT kind FROM notification_outbox").fetchall()
        assert rows == []

    def test_all_supported_kinds_accepted(self, outbox_db):
        for kind in SUPPORTED_KINDS:
            push_notification(kind, "ref-x", {"kind": kind})

        kinds = {i["kind"] for i in drain_outbox()}
        assert kinds == set(SUPPORTED_KINDS)


class TestDrainKindFilter:
    """按 kind 过滤 drain。"""

    def test_drain_filters_by_kind(self, outbox_db):
        push_notification("goal", "g-1", {"n": 1})
        push_notification("off_peak_task", "o-1", {"n": 2})
        push_notification("scheduled_task", "s-1", {"n": 3})

        assert len(drain_outbox(kind="goal")) == 1
        assert len(drain_outbox(kind="off_peak_task")) == 1
        assert len(drain_outbox(kind="scheduled_task")) == 1
        assert len(drain_outbox()) == 3

    def test_drain_does_not_auto_mark_delivered(self, outbox_db):
        push_notification("goal", "g-1", {"n": 1})

        drain_outbox(kind="goal")
        assert pending_count("goal") == 1

    def test_mark_delivered_removes_from_pending(self, outbox_db):
        push_notification("goal", "g-1", {"n": 1})
        items = drain_outbox(kind="goal")

        assert mark_delivered([items[0]["outbox_id"]]) == 1
        assert pending_count("goal") == 0
        assert drain_outbox(kind="goal") == []

    def test_mark_delivered_is_idempotent(self, outbox_db):
        push_notification("goal", "g-1", {"n": 1})
        items = drain_outbox(kind="goal")

        assert mark_delivered([items[0]["outbox_id"]]) == 1
        assert mark_delivered([items[0]["outbox_id"]]) == 0


class TestPendingCounts:
    """诊断计数。"""

    def test_pending_count_by_kind(self, outbox_db):
        push_notification("goal", "g-1", {"n": 1})
        push_notification("goal", "g-2", {"n": 2})
        push_notification("off_peak_task", "o-1", {"n": 3})

        assert pending_count("goal") == 2
        assert pending_count("off_peak_task") == 1
        assert pending_count() == 3

    def test_pending_counts_by_kind_covers_all_kinds(self, outbox_db):
        push_notification("scheduled_task", "s-1", {"n": 1})

        counts = pending_counts_by_kind()
        assert set(counts) == set(SUPPORTED_KINDS)
        assert counts["scheduled_task"] == 1
        assert counts["goal"] == 0


class TestTypedPushHelpers:
    """类型化 push helper。"""

    def test_push_scheduled_notification(self, outbox_db):
        push_scheduled_notification("task-1", "daily_report", "sess-1", None)

        items = drain_outbox(kind="scheduled_task")
        assert len(items) == 1
        item = items[0]
        assert item["outbox_id"] == "notif_scheduled_task_task-1"
        assert item["kind"] == "scheduled_task"
        assert item["task_id"] == "task-1"
        assert item["task_name"] == "daily_report"
        assert item["session_id"] == "sess-1"
        assert item["status"] == "succeeded"

    def test_push_scheduled_notification_failure_payload(self, outbox_db):
        push_scheduled_notification("task-1", "daily_report", "sess-1", "boom")

        item = drain_outbox(kind="scheduled_task")[0]
        assert item["status"] == "failed"
        assert item["body"] == "boom"

    def test_push_off_peak_notification(self, outbox_db):
        push_off_peak_notification("off-1", "整理笔记", None)

        item = drain_outbox(kind="off_peak_task")[0]
        assert item["outbox_id"] == "notif_off_peak_task_off-1"
        assert item["kind"] == "off_peak_task"
        assert item["task_id"] == "off-1"
        # MEDIUM-1 修正：title 放格式化显示字符串，与 scheduled_task 对齐
        assert item["title"] == "✅ 闲时任务已完成：整理笔记"
        assert item["status"] == "succeeded"
        assert "title_display" not in item  # 冗余键已移除

    def test_push_off_peak_notification_failure_payload(self, outbox_db):
        push_off_peak_notification("off-1", "整理笔记", "boom")

        item = drain_outbox(kind="off_peak_task")[0]
        assert item["status"] == "failed"
        assert item["title"] == "❌ 闲时任务失败：整理笔记"
        assert item["body"] == "boom"

    def test_typed_push_is_idempotent(self, outbox_db):
        push_scheduled_notification("task-1", "daily_report", "sess-1", None)
        push_scheduled_notification("task-1", "daily_report", "sess-1", None)

        assert len(drain_outbox(kind="scheduled_task")) == 1


class TestSchedulerMigration:
    """scheduler 内存队列已移除，通知走 outbox。

    用 AST 而非源码文本匹配：源码注释里提到旧属性名是合理的（解释迁移背景），
    真正要断言的是"代码里不再有该属性 / 该方法"。
    """

    def test_scheduler_no_longer_has_in_memory_queue(self):
        from backend.services import scheduler as scheduler_mod

        with open(scheduler_mod.__file__, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())

        attr_names = {
            node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
        }
        func_names = {
            node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
        }
        assert "_pending_notifications" not in attr_names
        assert "drain_pending_notifications" not in func_names

    def test_scheduler_pushes_via_outbox(self):
        from backend.services import scheduler as scheduler_mod

        with open(scheduler_mod.__file__, encoding="utf-8") as fh:
            content = fh.read()
        assert "push_scheduled_notification" in content
        assert "from backend.services.notification_outbox import" in content
