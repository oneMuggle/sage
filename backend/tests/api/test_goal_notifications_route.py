"""pending 通知端点包含 goal_notifications 键的回归测试（TEC M0.8）。

goal 终态通知已从进程内 deque 迁入持久化 ``notification_outbox``：
拉取不再自动消费，消费方需调 ``POST /scheduled/notifications/ack`` 回执。
"""

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

import backend.services.scheduler as scheduler_mod
from backend.domain.autonomous_goals import Goal, GoalStatus
from backend.main import app
from backend.services import notification_outbox
from backend.services.scheduler import SchedulerService


@pytest.fixture(autouse=True)
def scheduler(monkeypatch, tmp_path):
    """路由依赖进程级 SchedulerService；测试期注入一个隔离实例。

    ``backend/api/scheduled_router.py`` 在 import 时就捕获了
    ``backend.services.scheduler.get_scheduler_service`` 函数对象，该函数在
    调用时读取模块全局 ``_global_service``，因此 monkeypatch 该全局即可生效。
    """
    svc = SchedulerService(
        store_path=tmp_path / "scheduled_tasks.json",
        message_repo=MagicMock(),
        session_repo=MagicMock(),
    )
    monkeypatch.setattr(scheduler_mod, "_global_service", svc)
    return svc


def test_pending_notifications_includes_goal_key():
    client = TestClient(app)
    resp = client.get("/api/v1/scheduled/notifications/pending")
    assert resp.status_code == 200
    body = resp.json()
    assert "goal_notifications" in body
    assert isinstance(body["goal_notifications"], list)
    # 既有键语义不变
    assert "scheduled_tasks" in body
    assert "todo_reminders" in body
    assert "background_tasks" in body


def test_pending_notifications_returns_goal_outbox_items():
    """outbox 里的 goal 终态通知经端点以 goal_notifications 键返回。"""
    notification_outbox.push_goal_notification(
        Goal(id="g-route-1", name="路由目标", description="", status=GoalStatus.COMPLETED)
    )

    client = TestClient(app)
    resp = client.get("/api/v1/scheduled/notifications/pending")
    assert resp.status_code == 200
    items = resp.json()["goal_notifications"]
    assert len(items) == 1
    assert items[0]["goal_id"] == "g-route-1"
    assert items[0]["status"] == "succeeded"
    assert items[0]["outbox_id"]


<<<<<<< HEAD
=======
def test_pending_notifications_splits_off_peak_tasks():
    """Phase 1: off_peak_task 通知独立成桶，不再混入 background_tasks。"""
    notification_outbox.push_off_peak_notification(
        task_id="op-route-1", title="路线闲时任务", error=None
    )

    client = TestClient(app)
    resp = client.get("/api/v1/scheduled/notifications/pending")
    assert resp.status_code == 200
    body = resp.json()
    assert any(it["task_id"] == "op-route-1" for it in body["off_peak_tasks"])
    assert all(
        it.get("kind") != "off_peak_task" for it in body["background_tasks"]
    )


>>>>>>> origin/main
def test_ack_marks_goal_notification_delivered():
    """拉取不消费：未回执时重复返回；回执后不再出现。"""
    notification_outbox.push_goal_notification(
        Goal(id="g-route-2", name="待回执目标", description="", status=GoalStatus.FAILED)
    )

    client = TestClient(app)
    first = client.get("/api/v1/scheduled/notifications/pending").json()
    outbox_id = first["goal_notifications"][0]["outbox_id"]

    # 未回执 → 再次拉取仍在（at-least-once）
    again = client.get("/api/v1/scheduled/notifications/pending").json()
    assert any(it["outbox_id"] == outbox_id for it in again["goal_notifications"])

    ack = client.post(
        "/api/v1/scheduled/notifications/ack",
        json={"outbox_ids": [outbox_id]},
    )
    assert ack.status_code == 200
    assert ack.json()["acknowledged"] == 1

    after = client.get("/api/v1/scheduled/notifications/pending").json()
    assert after["goal_notifications"] == []


def test_ack_empty_is_ok():
    client = TestClient(app)
    resp = client.post("/api/v1/scheduled/notifications/ack", json={"outbox_ids": []})
    assert resp.status_code == 200
    assert resp.json()["acknowledged"] == 0
