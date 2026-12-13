"""后台子代理交付账本仓储测试（P1-1，2026-12-09）。"""

from __future__ import annotations

import pytest

from backend.data import database as db_mod


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    monkeypatch.setenv("SAGE_DB_PATH", str(db))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()
    from backend.data.agent_delivery_repo import AgentDeliveryRepository

    return AgentDeliveryRepository()


def _record(repo, **overrides):
    params = {
        "session_id": "s-1",
        "handle_id": "bg-abc",
        "kind": "completed",
        "description": "research topic",
        "content": "done",
    }
    params.update(overrides)
    return repo.record(**params)


def test_record_returns_delivery_id_and_dedupes(repo):
    first = _record(repo)
    assert isinstance(first, str)
    assert first.startswith("adl-")
    # 同一 (session_id, handle_id, kind) 重复记录 → no-op
    assert _record(repo) is None
    # 不同 kind 是不同结果（例如取消后又有完成，防御场景）
    assert _record(repo, kind="failed", content="boom") is not None


def test_list_pending_orders_and_limits(repo):
    ids = [_record(repo, handle_id=f"bg-{i}", description=f"task-{i}") for i in range(3)]
    pending = repo.list_pending("s-1", limit=2)
    assert [item.handle_id for item in pending] == ["bg-0", "bg-1"]
    assert all(item.is_pending for item in pending)
    assert {item.delivery_id for item in pending}.issubset(set(ids))
    assert repo.list_pending("s-other") == []


def test_mark_delivered_removes_from_pending(repo):
    delivery_id = _record(repo)
    repo.mark_delivered(delivery_id)
    assert repo.list_pending("s-1") == []
    # 幂等：重复标记不报错
    repo.mark_delivered(delivery_id)


def test_mark_dropped_removes_from_pending(repo):
    delivery_id = _record(repo)
    repo.mark_dropped(delivery_id)
    assert repo.list_pending("s-1") == []
