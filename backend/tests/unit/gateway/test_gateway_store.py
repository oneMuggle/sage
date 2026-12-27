"""网关库（gateway.db）单元测试。"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.auth_gateway.store import DuplicateUsernameError, GatewayStore


@pytest.fixture()
def store(tmp_path: Path) -> GatewayStore:
    return GatewayStore(tmp_path / "gateway.db")


def test_create_and_get_account(store: GatewayStore) -> None:
    account = store.create_account("alice", "hash-1", display_name="Alice", now=100)
    assert account["username"] == "alice"
    assert account["role"] == "user"
    assert account["disabled"] is False
    assert account["created_at"] == 100
    assert "password_hash" not in account

    row = store.get_account_row(account["id"])
    assert row is not None
    assert row["password_hash"] == "hash-1"
    by_name = store.get_account_row_by_username("alice")
    assert by_name is not None
    assert by_name["id"] == account["id"]
    assert store.get_account_row("missing") is None
    assert store.get_account("missing") is None


def test_duplicate_and_invalid_usernames_rejected(store: GatewayStore) -> None:
    store.create_account("alice", "h")
    with pytest.raises(DuplicateUsernameError):
        store.create_account("alice", "h2")
    with pytest.raises(ValueError, match="用户名"):
        store.create_account("", "h")
    with pytest.raises(ValueError, match="用户名"):
        store.create_account("x" * 65, "h")
    with pytest.raises(ValueError, match="role"):
        store.create_account("bob", "h", role="superuser")


def test_update_account_fields(store: GatewayStore) -> None:
    account = store.create_account("bob", "h")
    updated = store.update_account(
        account["id"], disabled=True, display_name="Bob", role="admin"
    )
    assert updated is not None
    assert updated["disabled"] is True
    assert updated["display_name"] == "Bob"
    assert updated["role"] == "admin"
    with pytest.raises(ValueError, match="role"):
        store.update_account(account["id"], role="superuser")
    assert store.set_password_hash(account["id"], "h2")
    assert store.get_account_row(account["id"])["password_hash"] == "h2"
    assert store.set_password_hash("nope", "h2") is False


def test_session_lifecycle(store: GatewayStore) -> None:
    account = store.create_account("carol", "h")
    session = store.create_session("sid1", account["id"], expires_at=200, now=100)
    assert session["last_seen"] == 100
    assert store.get_session("sid1")["account_id"] == account["id"]

    store.touch_session("sid1", 150)
    assert store.get_session("sid1")["last_seen"] == 150

    assert store.purge_expired_sessions(199) == 0
    assert store.purge_expired_sessions(200) == 1
    assert store.get_session("sid1") is None


def test_delete_sessions_for_account(store: GatewayStore) -> None:
    account = store.create_account("dave", "h")
    store.create_session("s1", account["id"], expires_at=999)
    store.create_session("s2", account["id"], expires_at=999)
    assert store.delete_sessions_for_account(account["id"]) == 2
    assert store.delete_session("s1") is False


def test_instance_upsert_update_and_list(store: GatewayStore) -> None:
    row = store.upsert_instance(
        "acc1",
        port=8766,
        data_dir="/d/acc1",
        db_path="/d/acc1/sage.db",
        state="stopped",
        now=10,
    )
    assert row["port"] == 8766
    assert row["state"] == "stopped"
    assert row["started_at"] == 10

    row = store.update_instance("acc1", state="running", pid=1234, last_health=20)
    assert row is not None
    assert row["state"] == "running"
    assert row["pid"] == 1234
    assert row["last_health"] == 20

    store.upsert_instance(
        "acc2", port=8767, data_dir="/d/acc2", db_path="/d/acc2/sage.db"
    )
    assert [r["account_id"] for r in store.list_instances()] == ["acc1", "acc2"]
    assert store.get_instance("missing") is None
    with pytest.raises(ValueError, match="未知实例字段"):
        store.update_instance("acc1", bogus=1)
