"""X2：pending 端点 quiet_hours 注释块 + 通知历史端点的 API 回归测试。

覆盖：
- ``GET /scheduled/notifications/pending`` 响应包含 ``quiet_hours`` 块，
  查询参数（enabled/start/end）经后端回显并按本机时钟标注 ``in_window``
- ``project_health`` / ``todo_reminders`` 由 outbox 分桶供给（X2 三路迁移后）
- ``GET /scheduled/notifications/history`` 返回被覆盖的旧通知

与 ``test_goal_notifications_route.py`` 同构：测试期注入隔离 SchedulerService。
"""

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

import backend.services.scheduler as scheduler_mod
from backend.main import app
from backend.services import notification_outbox
from backend.services.scheduler import SchedulerService


@pytest.fixture(autouse=True)
def scheduler(monkeypatch, tmp_path):
    svc = SchedulerService(
        store_path=tmp_path / "scheduled_tasks.json",
        message_repo=MagicMock(),
        session_repo=MagicMock(),
    )
    monkeypatch.setattr(scheduler_mod, "_global_service", svc)
    return svc


def test_pending_includes_quiet_hours_block():
    client = TestClient(app)
    body = client.get("/api/v1/scheduled/notifications/pending").json()
    assert "quiet_hours" in body
    qh = body["quiet_hours"]
    assert qh["enabled"] is False
    assert qh["in_window"] is False
    assert qh["start_hour"] == 22
    assert qh["end_hour"] == 8
    assert qh["checked_at"]


def test_pending_quiet_hours_echoes_query_params():
    client = TestClient(app)
    body = client.get(
        "/api/v1/scheduled/notifications/pending",
        params={
            "quiet_hours_enabled": "true",
            "quiet_hours_start": 0,
            "quiet_hours_end": 0,
        },
    ).json()
    qh = body["quiet_hours"]
    assert qh["enabled"] is True
    assert qh["start_hour"] == 0
    assert qh["end_hour"] == 0
    # start == end 是空窗口，永不在静默中
    assert qh["in_window"] is False


def test_pending_splits_project_health_and_todo_reminders():
    notification_outbox.push_project_health_notification(
        "p-x2", "warning", {"kind": "project_health", "title": "里程碑逾期"}
    )
    notification_outbox.push_todo_reminder_notification(
        "9:1h", {"kind": "todo_reminder", "title": "待办即将到期"}
    )

    client = TestClient(app)
    body = client.get("/api/v1/scheduled/notifications/pending").json()
    assert any(it["title"] == "里程碑逾期" for it in body["project_health"])
    assert any(it["title"] == "待办即将到期" for it in body["todo_reminders"])
    # 两路不再混入后台桶
    assert all(
        it.get("kind") not in ("project_health", "todo_reminder")
        for it in body["background_tasks"]
    )


def test_history_endpoint_lists_superseded_notifications():
    notification_outbox.push_notification("goal", "g-x2", {"title": "v1"})
    notification_outbox.push_notification("goal", "g-x2", {"title": "v2"})

    client = TestClient(app)
    body = client.get(
        "/api/v1/scheduled/notifications/history", params={"kind": "goal"}
    ).json()
    assert body["count"] >= 1
    assert any(it.get("title") == "v1" for it in body["items"])
    assert all(it["kind"] == "goal" for it in body["items"])
