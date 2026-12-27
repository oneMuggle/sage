"""网关认证原语：口令哈希（stdlib scrypt）、会话令牌、本地账号 Provider、审计日志。

口令哈希选 stdlib scrypt（hashlib，N=2^14 / r=8 / p=1）：这是对计划
§5.2「argon2id」的显式偏离——内网部署零新增 pip 依赖；当前参数单次约
50ms/16MiB，满足内网小团队登录场景。存储格式
``scrypt$N$r$p$salt_b64$dk_b64`` 自带参数，可平滑切换到 argon2id 或更高
scrypt 参数（校验侧仅接受下方已知安全参数集合）。
"""
from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from backend.auth_gateway.store import GatewayStore

logger = logging.getLogger(__name__)

DEFAULT_SESSION_TTL = 7 * 24 * 3600
TOUCH_INTERVAL = 60
_SCRYPT_N = 2 ** 14
_SCRYPT_R = 8
_SCRYPT_P = 1
_DK_LEN = 32
_SALT_BYTES = 16
_TOKEN_BYTES = 32
_MIN_PASSWORD_LEN = 8
_ALLOWED_SCRYPT_N = frozenset({2 ** 14, 2 ** 15, 2 ** 16, 2 ** 17})
_ALLOWED_SCRYPT_R = frozenset({8})
_ALLOWED_SCRYPT_P = frozenset({1, 2, 4})
_DUMMY_HASH: Optional[str] = None


def hash_password(password: str) -> str:
    """生成 scrypt 口令哈希；口令不足 8 位抛 ValueError。"""
    if not isinstance(password, str) or len(password) < _MIN_PASSWORD_LEN:
        raise ValueError(f"口令至少 {_MIN_PASSWORD_LEN} 位")
    salt = os.urandom(_SALT_BYTES)
    dk = hashlib.scrypt(
        password.encode("utf-8"), salt=salt,
        n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_DK_LEN,
    )
    return "scrypt$%d$%d$%d$%s$%s" % (
        _SCRYPT_N,
        _SCRYPT_R,
        _SCRYPT_P,
        base64.urlsafe_b64encode(salt).decode("ascii"),
        base64.urlsafe_b64encode(dk).decode("ascii"),
    )


def verify_password(password: str, stored: str) -> bool:
    """常量时间口令校验；畸形存储返回 False。"""
    if not isinstance(password, str) or not isinstance(stored, str):
        return False
    try:
        scheme, n_s, r_s, p_s, salt_b64, dk_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n_s), int(r_s), int(p_s)
        if (
            n not in _ALLOWED_SCRYPT_N
            or r not in _ALLOWED_SCRYPT_R
            or p not in _ALLOWED_SCRYPT_P
        ):
            return False
        salt = base64.urlsafe_b64decode(salt_b64)
        expected = base64.urlsafe_b64decode(dk_b64)
        maxmem = max(32 * 1024 * 1024, 128 * n * r * 2)
        dk = hashlib.scrypt(
            password.encode("utf-8"), salt=salt,
            n=n, r=r, p=p, dklen=len(expected), maxmem=maxmem,
        )
        return hmac.compare_digest(dk, expected)
    except (ValueError, TypeError, MemoryError, binascii.Error):
        return False


def _dummy_hash() -> str:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password("dummy-password-for-timing")
    return _DUMMY_HASH


class LocalAccountProvider:
    """本地账号 Provider；LDAP/OIDC 可按同接口在后续迭代接入。"""

    def __init__(self, store: GatewayStore) -> None:
        self._store = store

    def authenticate(self, username: str, password: str) -> Optional[Dict[str, Any]]:
        row = self._store.get_account_row_by_username(username)
        if row is None:
            verify_password(password, _dummy_hash())  # 等时化，避免用户名枚举
            return None
        if row["disabled"]:
            verify_password(password, row["password_hash"])
            return None
        if not verify_password(password, row["password_hash"]):
            return None
        return row


def mint_session_token() -> str:
    return secrets.token_urlsafe(_TOKEN_BYTES)


def session_id_for_token(token: str) -> str:
    """库内只存会话令牌的 SHA-256（cookie 与库各自的泄漏面分离）。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_session(
    store: GatewayStore,
    account_id: str,
    *,
    ttl: int = DEFAULT_SESSION_TTL,
    now: Optional[float] = None,
) -> Tuple[str, Dict[str, Any]]:
    """签发会话：返回 ``(cookie 令牌, 会话记录)``。"""
    ts = int(now if now is not None else time.time())
    token = mint_session_token()
    session = store.create_session(
        session_id_for_token(token), account_id, expires_at=ts + int(ttl), now=ts
    )
    return token, session


def resolve_session(
    store: GatewayStore,
    token: Optional[str],
    *,
    now: Optional[float] = None,
) -> Optional[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """解析会话 cookie → ``(session, account)``；过期/禁用/未知一律 None。"""
    if not token:
        return None
    session_id = session_id_for_token(token)
    session = store.get_session(session_id)
    if session is None:
        return None
    ts = int(now if now is not None else time.time())
    if session["expires_at"] <= ts:
        store.delete_session(session_id)
        return None
    account = store.get_account_row(session["account_id"])
    if account is None or account["disabled"]:
        return None
    if ts - session["last_seen"] >= TOUCH_INTERVAL:
        store.touch_session(session_id, ts)
    return session, account


class AuditLog:
    """认证/管理审计（JSONL 追加；写失败只记日志不阻塞主流程）。"""

    def __init__(self, path: Optional[Path]) -> None:
        self.path = path

    def record(self, event: str, **fields: Any) -> None:
        if self.path is None:
            return
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "event": event,
            **fields,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
            with contextlib.suppress(OSError):
                self.path.chmod(0o600)
        except OSError:
            logger.warning("gateway audit write failed: %s", self.path)


__all__ = [
    "AuditLog",
    "DEFAULT_SESSION_TTL",
    "LocalAccountProvider",
    "hash_password",
    "issue_session",
    "mint_session_token",
    "resolve_session",
    "session_id_for_token",
    "verify_password",
]
