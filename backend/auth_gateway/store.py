"""网关持久化：gateway.db（accounts / auth_sessions / user_instances）。

网关库与每用户实例库（sage.db）分离：网关只存账号、会话与实例登记；
账号对应的用户数据/数据库路径记录在 user_instances 表（实例监管据此注入
SAGE_USER_DATA_DIR / SAGE_DB_PATH）。设计见
docs/technical/238-gateway-auth-isolation.md。
"""
from __future__ import annotations

import contextlib
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Union

_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  id TEXT PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  display_name TEXT,
  role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user','admin')),
  disabled INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_sessions (
  id TEXT PRIMARY KEY,
  account_id TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  last_seen INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_account ON auth_sessions(account_id);
CREATE TABLE IF NOT EXISTS user_instances (
  account_id TEXT PRIMARY KEY,
  port INTEGER NOT NULL,
  pid INTEGER,
  state TEXT NOT NULL DEFAULT 'stopped',
  data_dir TEXT NOT NULL,
  db_path TEXT NOT NULL,
  started_at INTEGER,
  last_health INTEGER
);
"""

_INSTANCE_FIELDS = frozenset(
    {"port", "pid", "state", "data_dir", "db_path", "started_at", "last_health"}
)


class DuplicateUsernameError(ValueError):
    """用户名已存在。"""


def _public_account(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row.get("display_name"),
        "role": row["role"],
        "disabled": bool(row["disabled"]),
        "created_at": row["created_at"],
    }


class GatewayStore:
    """gateway.db 的轻量数据访问层（短连接 + 进程内锁，适合低并发管理面）。"""

    def __init__(self, path: Union[str, Path]) -> None:
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.RLock()
        with self._lock, self._db() as conn:
            conn.executescript(_SCHEMA)
        for suffix in ("", "-wal", "-shm"):
            with contextlib.suppress(OSError):
                Path(self.path + suffix).chmod(0o600)

    @contextlib.contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ── 账号 ────────────────────────────────────────────────────────────

    def create_account(
        self,
        username: str,
        password_hash: str,
        *,
        display_name: Optional[str] = None,
        role: str = "user",
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        username = (username or "").strip()
        if not 1 <= len(username) <= 64:
            raise ValueError("用户名需为 1-64 个字符")
        if role not in ("user", "admin"):
            raise ValueError("role 必须是 user 或 admin")
        account_id = uuid.uuid4().hex
        ts = int(now if now is not None else time.time())
        with self._lock, self._db() as conn:
            try:
                conn.execute(
                    "INSERT INTO accounts"
                    " (id, username, password_hash, display_name, role, disabled, created_at)"
                    " VALUES (?, ?, ?, ?, ?, 0, ?)",
                    (account_id, username, password_hash, display_name, role, ts),
                )
            except sqlite3.IntegrityError:
                raise DuplicateUsernameError(f"用户名已存在: {username}") from None
            row = conn.execute(
                "SELECT * FROM accounts WHERE id = ?", (account_id,)
            ).fetchone()
        assert row is not None
        return _public_account(dict(row))

    def get_account_row(self, account_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._db() as conn:
            row = conn.execute(
                "SELECT * FROM accounts WHERE id = ?", (account_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def get_account_row_by_username(self, username: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._db() as conn:
            row = conn.execute(
                "SELECT * FROM accounts WHERE username = ?",
                ((username or "").strip(),),
            ).fetchone()
        return dict(row) if row is not None else None

    def get_account(self, account_id: str) -> Optional[Dict[str, Any]]:
        row = self.get_account_row(account_id)
        return _public_account(row) if row is not None else None

    def list_accounts(self) -> List[Dict[str, Any]]:
        with self._lock, self._db() as conn:
            rows = conn.execute(
                "SELECT * FROM accounts ORDER BY created_at, username"
            ).fetchall()
        return [_public_account(dict(row)) for row in rows]

    def update_account(
        self,
        account_id: str,
        *,
        disabled: Optional[bool] = None,
        display_name: Optional[str] = None,
        role: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        sets: List[str] = []
        params: List[Any] = []
        if disabled is not None:
            sets.append("disabled = ?")
            params.append(1 if disabled else 0)
        if display_name is not None:
            sets.append("display_name = ?")
            params.append(display_name)
        if role is not None:
            if role not in ("user", "admin"):
                raise ValueError("role 必须是 user 或 admin")
            sets.append("role = ?")
            params.append(role)
        if not sets:
            return self.get_account(account_id)
        params.append(account_id)
        with self._lock, self._db() as conn:
            conn.execute(
                f"UPDATE accounts SET {', '.join(sets)} WHERE id = ?", params
            )
            row = conn.execute(
                "SELECT * FROM accounts WHERE id = ?", (account_id,)
            ).fetchone()
        return _public_account(dict(row)) if row is not None else None

    def set_password_hash(self, account_id: str, password_hash: str) -> bool:
        with self._lock, self._db() as conn:
            cursor = conn.execute(
                "UPDATE accounts SET password_hash = ? WHERE id = ?",
                (password_hash, account_id),
            )
        return cursor.rowcount > 0

    # ── 会话（id 为令牌的 SHA-256，见 auth.session_id_for_token） ─────────

    def create_session(
        self,
        session_id: str,
        account_id: str,
        *,
        expires_at: int,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        ts = int(now if now is not None else time.time())
        with self._lock, self._db() as conn:
            conn.execute(
                "INSERT INTO auth_sessions"
                " (id, account_id, created_at, expires_at, last_seen)"
                " VALUES (?, ?, ?, ?, ?)",
                (session_id, account_id, ts, int(expires_at), ts),
            )
        return {
            "id": session_id,
            "account_id": account_id,
            "created_at": ts,
            "expires_at": int(expires_at),
            "last_seen": ts,
        }

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._db() as conn:
            row = conn.execute(
                "SELECT * FROM auth_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def touch_session(self, session_id: str, now: float) -> None:
        with self._lock, self._db() as conn:
            conn.execute(
                "UPDATE auth_sessions SET last_seen = ? WHERE id = ?",
                (int(now), session_id),
            )

    def delete_session(self, session_id: str) -> bool:
        with self._lock, self._db() as conn:
            cursor = conn.execute(
                "DELETE FROM auth_sessions WHERE id = ?", (session_id,)
            )
        return cursor.rowcount > 0

    def delete_sessions_for_account(self, account_id: str) -> int:
        with self._lock, self._db() as conn:
            cursor = conn.execute(
                "DELETE FROM auth_sessions WHERE account_id = ?", (account_id,)
            )
        return cursor.rowcount

    def purge_expired_sessions(self, now: float) -> int:
        with self._lock, self._db() as conn:
            cursor = conn.execute(
                "DELETE FROM auth_sessions WHERE expires_at <= ?", (int(now),)
            )
        return cursor.rowcount

    # ── 实例登记 ────────────────────────────────────────────────────────

    def upsert_instance(
        self,
        account_id: str,
        *,
        port: int,
        data_dir: str,
        db_path: str,
        state: str = "stopped",
        pid: Optional[int] = None,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        ts = int(now if now is not None else time.time())
        with self._lock, self._db() as conn:
            conn.execute(
                "INSERT INTO user_instances"
                " (account_id, port, pid, state, data_dir, db_path, started_at, last_health)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, NULL)"
                " ON CONFLICT(account_id) DO UPDATE SET"
                " port = excluded.port, pid = excluded.pid, state = excluded.state,"
                " data_dir = excluded.data_dir, db_path = excluded.db_path,"
                " started_at = excluded.started_at",
                (account_id, int(port), pid, state, data_dir, db_path, ts),
            )
            row = conn.execute(
                "SELECT * FROM user_instances WHERE account_id = ?", (account_id,)
            ).fetchone()
        assert row is not None
        return dict(row)

    def update_instance(
        self, account_id: str, **fields: Any
    ) -> Optional[Dict[str, Any]]:
        unknown = set(fields) - _INSTANCE_FIELDS
        if unknown:
            raise ValueError(f"未知实例字段: {', '.join(sorted(unknown))}")
        if not fields:
            return self.get_instance(account_id)
        sets = ", ".join(f"{key} = ?" for key in fields)
        params = [*fields.values(), account_id]
        with self._lock, self._db() as conn:
            conn.execute(
                f"UPDATE user_instances SET {sets} WHERE account_id = ?", params
            )
            row = conn.execute(
                "SELECT * FROM user_instances WHERE account_id = ?", (account_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def get_instance(self, account_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._db() as conn:
            row = conn.execute(
                "SELECT * FROM user_instances WHERE account_id = ?", (account_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def list_instances(self) -> List[Dict[str, Any]]:
        with self._lock, self._db() as conn:
            rows = conn.execute(
                "SELECT * FROM user_instances ORDER BY port"
            ).fetchall()
        return [dict(row) for row in rows]


__all__ = ["DuplicateUsernameError", "GatewayStore"]
