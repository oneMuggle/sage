"""
MCP server configuration — multi-server schema + JSON file persistence.

Source of truth
---------------
Server definitions live in a structured JSON file
(``$SAGE_USER_DATA_DIR/mcp_servers.json``, falling back to
``<project>/backend/data/mcp_servers.json`` when the env var is unset,
mirroring the scheduled-tasks store convention). We deliberately do NOT
use ``settings_repo`` here: that store is a flat key/value preference
bucket serialized as JSON strings, while MCP server definitions are
structured, validated records that must survive schema checks, support
atomic writes, and remain diff-able/edit-able by hand. A dedicated file
keeps the contract explicit and avoids smuggling typed config through a
KV store.

Merge rules
-----------
1. Built-in defaults (currently: ``drawio``, enabled only when
   ``packages/drawio-mcp-server/dist/index.js`` exists — preserves the
   pre-M3 behavior).
2. User entries from the JSON file override built-ins by ``name``.

A missing or corrupt user file degrades to built-in defaults plus a
logged warning — startup never crashes because of MCP config.

Secrets
-------
Sensitive ``env`` / ``headers`` values (key names containing any
:data:`SENSITIVE_KEY_MARKERS` substring) are encrypted at rest with
SecretBox (``enc:`` prefix) on save and decrypted transparently on
load. Legacy plaintext entries keep working and are migrated on the
next save; when SecretBox is unavailable values stay plaintext
(honest degradation, same as ``secret_box`` semantics).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: Serializes every read-modify-write cycle on the user config file.
#: RLock (not Lock) because the pool's add_server holds it around the
#: duplicate check + upsert pair while upsert/delete re-acquire it
#: internally — one critical section, no self-deadlock.
_config_lock = threading.RLock()


def config_file_lock() -> threading.RLock:
    """Process-wide lock guarding user config file RMW cycles.

    Exposed so the REST-facing pool methods can wrap their
    check-then-act sequences (duplicate check + upsert) in the SAME
    critical section as the file write — otherwise concurrent routes
    race the read-modify-write and lose updates.
    """
    return _config_lock

#: Server name slug: lowercase alnum / underscore / hyphen, 1..64 chars.
#: Names become LLM-visible tool prefixes (``mcp__<server>__<tool>``),
#: so the charset is deliberately strict.
SERVER_NAME_REGEX = re.compile(r"^[a-z0-9_-]{1,64}$")

#: Built-in server name that cannot be deleted via the REST API.
BUILTIN_DRAWIO = "drawio"
BUILTIN_ZOTERO = "zotero"


class McpConfigError(ValueError):
    """Raised when an MCP server config fails validation."""


@dataclass(frozen=True)
class ServerConfig:
    """Immutable configuration for a single MCP server."""

    name: str
    # L10 (批次 C-3): url 非空 → streamable-HTTP 传输; 否则 command 走 stdio。
    command: str = ""
    args: Tuple[str, ...] = ()
    url: Optional[str] = None
    env: Dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    required: bool = False
    timeout_seconds: float = 30.0
    # R20-B: per-tool 级开关 —— 命中（原始名或 namespaced 名）的工具
    # 不注册进 registry。空 tuple = 全部暴露（默认行为不变）。
    disabled_tools: Tuple[str, ...] = ()
    # R34: HTTP 传输自定义鉴权头（仅 HttpClientMcpClient 消费；stdio 忽略）。
    headers: Dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # frozen dataclass: normalize list → tuple via object.__setattr__
        if not isinstance(self.args, tuple):
            object.__setattr__(self, "args", tuple(self.args))
        if not isinstance(self.disabled_tools, tuple):
            object.__setattr__(
                self, "disabled_tools", tuple(self.disabled_tools)
            )
        if not isinstance(self.headers, dict):
            object.__setattr__(self, "headers", dict(self.headers))

    def to_dict(self) -> Dict[str, object]:
        """JSON-serializable dict (for persistence / API responses)."""
        return {
            "name": self.name,
            "command": self.command,
            "args": list(self.args),
            "url": self.url,
            "env": dict(self.env),
            "enabled": self.enabled,
            "required": self.required,
            "timeout_seconds": self.timeout_seconds,
            "disabled_tools": list(self.disabled_tools),
            "headers": dict(self.headers),
        }


# Backwards-compatible alias: pre-M3 code (and the M1/M2 branches)
# imports McpServerConfig. The canonical name going forward is ServerConfig.
McpServerConfig = ServerConfig


def validate_server_config(
    name: str,
    command: str = "",
    args: Tuple[str, ...] = (),
    env: Optional[Dict[str, str]] = None,
    enabled: bool = True,
    required: bool = False,
    timeout_seconds: float = 30.0,
    url: Optional[str] = None,
    disabled_tools: Optional[Tuple[str, ...]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> ServerConfig:
    """Validate raw fields and return an immutable ServerConfig.

    Raises:
        McpConfigError: on invalid name slug, empty command, bad timeout,
            or non-string env/args entries.
    """
    env = dict(env or {})
    if not isinstance(name, str) or not SERVER_NAME_REGEX.match(name):
        raise McpConfigError(
            f"invalid server name {name!r}: must match ^[a-z0-9_-]{{1,64}}$"
        )
    # L10: url 与 command 二选一 (url 非空 → HTTP 传输)
    has_url = isinstance(url, str) and url.strip() != ""
    if has_url and not str(url).startswith(("http://", "https://")):
        raise McpConfigError(f"server {name!r}: url must start with http(s)://")
    if not has_url and (not isinstance(command, str) or not command.strip()):
        raise McpConfigError(
            f"server {name!r}: command must be a non-empty string when url is absent"
        )
    args = tuple(args)
    for arg in args:
        if not isinstance(arg, str):
            raise McpConfigError(
                f"server {name!r}: args entries must be strings, got {type(arg)!r}"
            )
    for key, value in env.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise McpConfigError(
                f"server {name!r}: env keys and values must be strings"
            )
    try:
        timeout = float(timeout_seconds)
    except (TypeError, ValueError):
        raise McpConfigError(
            f"server {name!r}: timeout_seconds must be a number"
        )
    if timeout <= 0:
        raise McpConfigError(
            f"server {name!r}: timeout_seconds must be > 0"
        )
    safe_headers: Dict[str, str] = {}
    if headers:
        for h_key, h_value in headers.items():
            if not isinstance(h_key, str) or not h_key.strip():
                raise McpConfigError(
                    f"server {name!r}: header names must be non-empty strings"
                )
            if not isinstance(h_value, str):
                raise McpConfigError(
                    f"server {name!r}: header values must be strings"
                )
            safe_headers[h_key.strip()] = h_value
    tools_disabled: Tuple[str, ...] = ()
    if disabled_tools:
        for entry in disabled_tools:
            if not isinstance(entry, str) or not entry.strip():
                raise McpConfigError(
                    f"server {name!r}: disabled_tools entries must be non-empty strings"
                )
        tools_disabled = tuple(dict.fromkeys(t.strip() for t in disabled_tools))
    return ServerConfig(
        name=name,
        command=command.strip() if isinstance(command, str) else "",
        args=args,
        url=url,
        env=env,
        enabled=bool(enabled),
        required=bool(required),
        timeout_seconds=timeout,
        disabled_tools=tools_disabled,
        headers=safe_headers,
    )


def _project_root() -> Path:
    """Return the sage project root directory."""
    return Path(__file__).resolve().parent.parent.parent


def get_user_config_path() -> Path:
    """Path of the user-writable MCP server config JSON.

    Honors ``SAGE_USER_DATA_DIR`` (injected by the packaged Electron app);
    falls back to ``<project>/backend/data/mcp_servers.json`` for
    ``npm run electron:dev`` where the env var is absent — same
    convention as the scheduled-tasks store.
    """
    user_data_dir = os.environ.get("SAGE_USER_DATA_DIR")
    if user_data_dir:
        return Path(user_data_dir) / "mcp_servers.json"
    return _project_root() / "backend" / "data" / "mcp_servers.json"


def builtin_server_configs() -> List[ServerConfig]:
    """Built-in server defaults.

    drawio: wired only when the bundled server entry point exists —
    preserves the pre-M3 "enabled if built" behavior.

    zotero: wired only when the zotero MCP server module exists. Reads
    the local Zotero SQLite database read-only (``?mode=ro``) so the
    user's running Zotero app is unaffected. ``ZOTERO_DB_PATH`` env var
    overrides the default path search (``~/Zotero``, ``%APPDATA%/Zotero/Zotero``).
    """
    root = _project_root()
    mcp_server_entry = root / "packages" / "drawio-mcp-server" / "dist" / "index.js"
    zotero_server_entry = root / "backend" / "mcp" / "servers" / "zotero" / "__main__.py"

    servers: List[ServerConfig] = []
    if mcp_server_entry.exists():
        env: Dict[str, str] = {
            "DRAWIO_BASE_URL": os.environ.get("DRAWIO_BASE_URL", "http://localhost:8080"),
        }
        chrome_path = os.environ.get("CHROME_PATH", "")
        if chrome_path:
            env["CHROME_PATH"] = chrome_path
        servers.append(
            ServerConfig(
                name=BUILTIN_DRAWIO,
                command="node",
                args=(str(mcp_server_entry),),
                env=env,
            )
        )
    if zotero_server_entry.exists():
        zotero_env: Dict[str, str] = {}
        # 2026-10-27 feat/zotero-llm-visible: 设置页配置的路径优先于环境变量。
        # 此前这里只读 env，用户从 UI 选的 DB 永远传不到 MCP 子进程 ——
        # 工具虽注册成功，读的却是默认位置/空路径，Zotero 对 LLM 形同不可见。
        # lazy import：config 在启动期被 import，避免把 data 层拉进模块加载链。
        try:
            from backend.zotero.paths import resolve_zotero_db_path

            zotero_db_path = resolve_zotero_db_path()
        except Exception:  # noqa: BLE001 — 配置构建不可因路径解析失败而失败
            zotero_db_path = os.environ.get("ZOTERO_DB_PATH", "")
        if zotero_db_path:
            zotero_env["ZOTERO_DB_PATH"] = zotero_db_path
        servers.append(
            ServerConfig(
                name=BUILTIN_ZOTERO,
                command=sys.executable,
                args=("-m", "backend.mcp.servers.zotero"),
                env=zotero_env,
            )
        )
    return servers


def builtin_names() -> List[str]:
    """Names of built-in servers (used by DELETE guard in the REST API)."""
    return [s.name for s in builtin_server_configs()]


def _config_from_dict(raw: Dict[str, object]) -> ServerConfig:
    """Parse one user JSON entry into a validated ServerConfig.

    env/headers 中的 SecretBox 密文在这里透明解密（旧明文条目原样兼容）。
    """
    # r64: url 必须透传——否则 HTTP 传输的用户服务器重启后退化为
    # command="" 被当无效条目跳过（丢失）。
    raw_url = raw.get("url")
    name = str(raw.get("name", ""))
    return validate_server_config(
        name=name,
        command=str(raw.get("command", "")),
        url=raw_url if isinstance(raw_url, str) and raw_url.strip() else None,
        args=tuple(raw.get("args") or ()),  # type: ignore[arg-type]
        disabled_tools=tuple(raw.get("disabled_tools") or ()),  # type: ignore[arg-type]
        headers=_decrypted_map(name, "headers", raw.get("headers")),
        env=_decrypted_map(name, "env", raw.get("env")),
        enabled=bool(raw.get("enabled", True)),
        required=bool(raw.get("required", False)),
        timeout_seconds=float(raw.get("timeout_seconds", 30.0) or 30.0),
    )


<<<<<<< HEAD
def load_user_server_configs(path: Optional[Path] = None) -> List[ServerConfig]:
=======
# ---- secrets at rest (SecretBox) -------------------------------------------

#: env / headers 键名包含这些子串（大小写不敏感）时视为敏感值，落盘前经
#: SecretBox 加密（enc: 前缀），读写两侧透明加解密。与 REST 脱敏共用
#: 同一组标记（backend/api/mcp_routes.py 引用本常量），避免清单漂移。
SENSITIVE_KEY_MARKERS = (
    "key",
    "token",
    "secret",
    "password",
    "auth",
    "credential",
    "pat",
    "private",
)


def is_sensitive_field(key: str) -> bool:
    """键名是否命中敏感标记（与 REST 脱敏口径一致）。"""
    lowered = key.lower()
    return any(marker in lowered for marker in SENSITIVE_KEY_MARKERS)


def _secret_account(server_name: str, section: str, key: str) -> str:
    return f"mcp:{server_name}:{section}:{key}"


def _encrypt_value(value: str, account: str) -> str:
    """敏感值落盘加密（幂等：已 enc: 包裹跳过；失败 fail-open 保留明文）。"""
    try:
        from backend.services.secret_box import encrypt_secret, is_wrapped
    except Exception:  # noqa: BLE001 — SecretBox 不可用时诚实降级为明文
        return value
    if not value or is_wrapped(value):
        return value
    try:
        return encrypt_secret(value, account)
    except Exception:  # noqa: BLE001 — 加密失败不阻断保存
        logger.warning("MCP config: encrypt failed for %s (kept plaintext)", account)
        return value


def _decrypt_value(value: str, account: str) -> str:
    """读侧解密：非密文原样返回；密文解密失败保留原密文并告警。

    保留原密文（而非清空）保证后续保存不会把磁盘上的密文覆盖成空串；
    运行时该值按未解密字符串使用会自然认证失败，提示用户重新录入凭据。
    """
    try:
        from backend.services.secret_box import decrypt_secret, is_wrapped
    except Exception:  # noqa: BLE001
        return value
    if not is_wrapped(value):
        return value
    try:
        return decrypt_secret(value)
    except Exception:  # noqa: BLE001 — 换机器/后端不可用：保留密文
        logger.error(
            "MCP config: decrypt failed for %s (ciphertext kept; re-enter the credential in settings)",
            account,
        )
        return value


def _persisted_dict(config: ServerConfig) -> Dict[str, object]:
    """to_dict + 敏感 env/headers 值加密（写盘前）。"""
    data = config.to_dict()
    for section in ("env", "headers"):
        mapping = data.get(section)
        if not isinstance(mapping, dict):
            continue
        data[section] = {
            key: (
                _encrypt_value(value, _secret_account(config.name, section, key))
                if isinstance(value, str) and is_sensitive_field(key)
                else value
            )
            for key, value in mapping.items()
        }
    return data


def _decrypted_map(server_name: str, section: str, mapping: object) -> Dict[str, object]:
    """读盘后把 env/headers 中 **敏感键** 的 enc: 密文解密回明文。

    与写侧 ``is_sensitive_field`` 口径对称：非敏感键即使以 ``enc:`` 开头
    也原样保留（不误解密、不清空）。
    """
    result: Dict[str, object] = {}
    if not isinstance(mapping, dict):
        return result
    for key, value in mapping.items():
        key_str = str(key)
        if isinstance(value, str) and is_sensitive_field(key_str):
            result[key_str] = _decrypt_value(
                value, _secret_account(server_name, section, key_str)
            )
        else:
            result[key_str] = value
    return result


def load_user_server_configs(path: Path | None = None) -> List[ServerConfig]:
>>>>>>> origin/main
    """Load user server configs from the JSON file.

    Missing file → empty list (not an error). Corrupt file or invalid
    entries → log a warning and return the salvageable subset; startup
    must never crash because of MCP config.
    """
    path = path or get_user_config_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        logger.warning("MCP user config unreadable (%s): %s", path, exc)
        return []

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        logger.warning("MCP user config corrupt (%s): %s — using defaults", path, exc)
        return []

    if not isinstance(parsed, dict) or not isinstance(parsed.get("servers"), list):
        logger.warning(
            'MCP user config has wrong shape (%s): expected {"servers": [...]} — using defaults',
            path,
        )
        return []

    configs: List[ServerConfig] = []
    seen: set = set()
    for entry in parsed["servers"]:
        if not isinstance(entry, dict):
            logger.warning("MCP user config: skipping non-object entry %r", entry)
            continue
        try:
            config = _config_from_dict(entry)
        except (McpConfigError, TypeError, ValueError) as exc:
            logger.warning("MCP user config: skipping invalid entry %r: %s", entry, exc)
            continue
        if config.name in seen:
            logger.warning("MCP user config: duplicate server name %r ignored", config.name)
            continue
        seen.add(config.name)
        configs.append(config)
    return configs


def save_user_server_configs(configs: List[ServerConfig], path: Optional[Path] = None) -> None:
    """Atomically persist user server configs (temp file + rename).

    Raises:
        McpConfigError: on duplicate names within the list.
        OSError: propagated from the filesystem (caller surfaces as 500).
    """
    path = path or get_user_config_path()
    names = [c.name for c in configs]
    if len(names) != len(set(names)):
        raise McpConfigError("duplicate server names in config list")

    payload = {"version": 1, "servers": [_persisted_dict(c) for c in configs]}
    path.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=".mcp_servers.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        Path(tmp_name).replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def load_server_configs(path: Optional[Path] = None) -> List[ServerConfig]:
    """Merged view: built-ins overlaid with user entries (user wins by name)."""
    merged: Dict[str, ServerConfig] = {}
    for config in builtin_server_configs():
        merged[config.name] = config
    for config in load_user_server_configs(path):
        merged[config.name] = config
    return list(merged.values())


def upsert_user_server_config(config: ServerConfig, path: Optional[Path] = None) -> List[ServerConfig]:
    """Insert or replace one user entry and persist atomically.

    The read-modify-write is one critical section under
    :func:`config_file_lock` — concurrent upserts/deletes serialize so
    no update is lost to an interleaved stale read.
    """
    with _config_lock:
        configs = [c for c in load_user_server_configs(path) if c.name != config.name]
        configs.append(config)
        save_user_server_configs(configs, path)
        return configs


def delete_user_server_config(name: str, path: Optional[Path] = None) -> bool:
    """Remove a user entry by name; returns True if an entry was removed.

    Serialized under :func:`config_file_lock` (see upsert).
    """
    with _config_lock:
        configs = load_user_server_configs(path)
        remaining = [c for c in configs if c.name != name]
        if len(remaining) == len(configs):
            return False
        save_user_server_configs(remaining, path)
        return True


# ---- backwards-compat shim -------------------------------------------------


def get_mcp_server_configs() -> List[ServerConfig]:
    """Deprecated pre-M3 entry point; use :func:`load_server_configs`."""
    return load_server_configs()
