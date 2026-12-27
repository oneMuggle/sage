"""网关认证原语测试：scrypt 哈希、会话签发/解析、Provider、审计日志。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.auth_gateway.auth import (
    AuditLog,
    LocalAccountProvider,
    hash_password,
    issue_session,
    resolve_session,
    session_id_for_token,
    verify_password,
)
from backend.auth_gateway.store import GatewayStore


def test_hash_and_verify_roundtrip() -> None:
    stored = hash_password("correct horse battery")
    assert stored.startswith("scrypt$")
    assert verify_password("correct horse battery", stored) is True
    assert verify_password("wrong password", stored) is False
    # 随机盐：同一口令两次哈希结果不同
    assert hash_password("correct horse battery") != stored


def test_hash_password_enforces_min_length() -> None:
    with pytest.raises(ValueError, match="至少"):
        hash_password("short")


def test_verify_password_rejects_malformed_stored() -> None:
    assert verify_password("whatever", "not-a-valid-hash") is False
    assert verify_password("whatever", "bcrypt$10$xx") is False
    assert verify_password("whatever", None) is False  # type: ignore[arg-type]


def test_local_provider_authenticate(tmp_path: Path) -> None:
    store = GatewayStore(tmp_path / "gateway.db")
    account = store.create_account("alice", hash_password("passw0rd!"))
    provider = LocalAccountProvider(store)

    row = provider.authenticate("alice", "passw0rd!")
    assert row is not None
    assert row["id"] == account["id"]
    assert provider.authenticate("alice", "wrong-pass") is None
    assert provider.authenticate("nobody", "passw0rd!") is None

    store.update_account(account["id"], disabled=True)
    assert provider.authenticate("alice", "passw0rd!") is None


def test_issue_and_resolve_session(tmp_path: Path) -> None:
    store = GatewayStore(tmp_path / "gateway.db")
    account = store.create_account("bob", hash_password("passw0rd!"))
    token, session = issue_session(store, account["id"], ttl=600, now=1000)
    assert session["id"] == session_id_for_token(token)
    assert session["expires_at"] == 1600
    assert store.get_session(session["id"]) is not None  # 库里是哈希而非明文令牌

    resolved = resolve_session(store, token, now=1100)
    assert resolved is not None
    assert resolved[0]["account_id"] == account["id"]
    assert resolved[1]["username"] == "bob"
    assert resolve_session(store, "bogus-token", now=1100) is None
    assert resolve_session(store, None, now=1100) is None


def test_expired_session_is_deleted_on_resolve(tmp_path: Path) -> None:
    store = GatewayStore(tmp_path / "gateway.db")
    account = store.create_account("bob", hash_password("passw0rd!"))
    token, _ = issue_session(store, account["id"], ttl=10, now=1000)
    assert resolve_session(store, token, now=1010) is None
    assert store.get_session(session_id_for_token(token)) is None


def test_disabled_account_session_is_rejected(tmp_path: Path) -> None:
    store = GatewayStore(tmp_path / "gateway.db")
    account = store.create_account("bob", hash_password("passw0rd!"))
    token, _ = issue_session(store, account["id"], ttl=600, now=1000)
    store.update_account(account["id"], disabled=True)
    assert resolve_session(store, token, now=1000) is None


def test_audit_log_appends_jsonl(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    audit = AuditLog(path)
    audit.record("login.succeeded", username="alice", ip="10.0.0.1")
    audit.record("login.failed", username="alice", ip="10.0.0.2")

    lines = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert [entry["event"] for entry in lines] == ["login.succeeded", "login.failed"]
    assert lines[0]["username"] == "alice"
    assert "ts" in lines[0]
    AuditLog(None).record("noop")  # 无路径时静默 no-op


def test_verify_password_rejects_out_of_range_scrypt_params() -> None:
    import base64

    salt = base64.urlsafe_b64encode(b"0" * 16).decode()
    dk = base64.urlsafe_b64encode(b"0" * 32).decode()
    low = f"scrypt$4096$8$1${salt}${dk}"
    high = f"scrypt${2 ** 30}$8$1${salt}${dk}"
    assert verify_password("whatever", low) is False
    assert verify_password("whatever", high) is False
