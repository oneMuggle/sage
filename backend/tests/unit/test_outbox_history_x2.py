"""X2：outbox 覆盖历史 + 未投递裁剪 + 新 kind 便利函数单元测试。

覆盖（``backend/services/notification_outbox.py``）：
- 幂等覆盖前旧行归档到 ``notification_outbox_history``（含 ``was_delivered``）
- 历史按 ``HISTORY_LIMIT`` 裁剪（只留最新 200 行）
- ``list_history`` 按 kind / outbox_id 过滤、最新在前
- ``prune_undelivered_kind`` 复刻原 deque 的 bounded 语义（只裁未投递行）
- 新 kind：``todo_reminder`` / ``project_health``（ref 含 severity）/ ``orch_run_*``

实现说明：内存 SQLite + 真实 outbox/history 表，覆盖模块的
``get_database``（与 ``test_tec_v2_outbox_idempotent.py`` 同款模式）。
Python 3.8 兼容：不使用括号化 ``with`` 与 PEP 604 联合类型写法。
"""

import sqlite3
from unittest.mock import patch

import pytest

from backend.services import notification_outbox
from backend.services.notification_outbox import (
    HISTORY_LIMIT,
    ORCH_RUN_KINDS,
    PROJECT_HEALTH_KIND,
    TODO_REMINDER_KIND,
    _make_outbox_id,
    drain_outbox,
    list_history,
    mark_delivered,
    pending_count,
    prune_undelivered_kind,
    push_notification,
    push_orch_run_notification,
    push_project_health_notification,
    push_todo_reminder_notification,
)

pytestmark = pytest.mark.unit


class _FakeDB:
    def __init__(self, conn):
        self._conn = conn

    def get_connection(self):
        return self._conn


@pytest.fixture()
def outbox_db():
    """内存 SQLite + 真实 notification_outbox / notification_outbox_history 表。"""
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
    conn.execute(
        """
        CREATE TABLE notification_outbox_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            outbox_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            superseded_at TEXT NOT NULL,
            was_delivered INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.commit()
    fake = _FakeDB(conn)
    with patch.object(notification_outbox, "get_database", return_value=fake):
        yield conn
    conn.close()


def _history_count(conn):
    return conn.execute(
        "SELECT COUNT(*) FROM notification_outbox_history"
    ).fetchone()[0]


class TestArchiveSuperseded:
    def test_overwrite_archives_previous_payload(self, outbox_db):
        push_notification("goal", "g1", {"title": "v1"})
        push_notification("goal", "g1", {"title": "v2"})

        current = drain_outbox(kind="goal")
        assert len(current) == 1
        assert current[0]["title"] == "v2"

        history = list_history(kind="goal")
        assert len(history) == 1
        assert history[0]["title"] == "v1"
        assert history[0]["was_delivered"] is False
        assert history[0]["outbox_id"] == _make_outbox_id("goal", "g1")
        assert history[0]["superseded_at"]

    def test_overwrite_after_delivery_marks_was_delivered(self, outbox_db):
        push_notification("goal", "g2", {"title": "v1"})
        rows = drain_outbox(kind="goal")
        mark_delivered([rows[0]["outbox_id"]])

        push_notification("goal", "g2", {"title": "v2"})
        history = list_history(kind="goal")
        assert len(history) == 1
        assert history[0]["was_delivered"] is True

    def test_first_push_does_not_create_history(self, outbox_db):
        push_notification("goal", "g3", {"title": "v1"})
        assert list_history(kind="goal") == []

    def test_history_is_trimmed_to_limit(self, outbox_db):
        for i in range(HISTORY_LIMIT + 5):
            push_notification("goal", "g-hot", {"title": f"v{i}"})
        assert _history_count(outbox_db) == HISTORY_LIMIT
        # 最新一条历史是倒数第二次 push
        latest = list_history(kind="goal", limit=1)
        assert latest[0]["title"] == f"v{HISTORY_LIMIT + 3}"


class TestListHistoryFilters:
    def test_filter_by_outbox_id(self, outbox_db):
        push_notification("goal", "g-a", {"title": "a1"})
        push_notification("goal", "g-b", {"title": "b1"})
        push_notification("goal", "g-a", {"title": "a2"})

        only_a = list_history(outbox_id=_make_outbox_id("goal", "g-a"))
        assert [item["title"] for item in only_a] == ["a1"]

    def test_newest_first_and_limit(self, outbox_db):
        for i in range(3):
            push_notification("goal", "g-n", {"title": f"v{i}"})
        items = list_history(kind="goal", limit=2)
        assert [item["title"] for item in items] == ["v1", "v0"]


class TestPruneUndeliveredKind:
    def test_keeps_newest_undelivered_rows(self, outbox_db):
        for i in range(5):
            push_todo_reminder_notification(f"t{i}", {"title": f"t{i}"})
        deleted = prune_undelivered_kind(TODO_REMINDER_KIND, 2)
        assert deleted == 3
        remaining = drain_outbox(kind=TODO_REMINDER_KIND, limit=10)
        assert [item["title"] for item in remaining] == ["t3", "t4"]

    def test_delivered_rows_are_untouched(self, outbox_db):
        for i in range(3):
            push_todo_reminder_notification(f"d{i}", {"title": f"d{i}"})
        rows = drain_outbox(kind=TODO_REMINDER_KIND, limit=10)
        mark_delivered([rows[0]["outbox_id"]])
        prune_undelivered_kind(TODO_REMINDER_KIND, 1)
        # 1 条已投递 + 1 条最新未投递
        total = outbox_db.execute(
            "SELECT COUNT(*) FROM notification_outbox WHERE kind = ?",
            (TODO_REMINDER_KIND,),
        ).fetchone()[0]
        assert total == 2
        assert pending_count(TODO_REMINDER_KIND) == 1


class TestNewKinds:
    def test_project_health_ref_groups_by_severity(self, outbox_db):
        push_project_health_notification(
            "p1", "warning", {"kind": PROJECT_HEALTH_KIND, "title": "w1"}
        )
        push_project_health_notification(
            "p1", "warning", {"kind": PROJECT_HEALTH_KIND, "title": "w2"}
        )
        push_project_health_notification(
            "p1", "critical", {"kind": PROJECT_HEALTH_KIND, "title": "c1"}
        )
        # 同项目同严重度覆盖 → 2 行（warning 最新 + critical）
        assert pending_count(PROJECT_HEALTH_KIND) == 2
        assert len(list_history(kind=PROJECT_HEALTH_KIND)) == 1

    def test_orch_run_unknown_kind_rejected(self, outbox_db):
        push_orch_run_notification("bogus_kind", "run-1", {"title": "x"})
        assert pending_count() == 0

    def test_orch_run_kind_accepted(self, outbox_db):
        assert "orch_run_completed" in ORCH_RUN_KINDS
        push_orch_run_notification(
            "orch_run_completed", "run-1", {"kind": "orch_run_completed"}
        )
        assert pending_count("orch_run_completed") == 1
