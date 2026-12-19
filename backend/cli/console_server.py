# ruff: noqa: T201
"""Headless 后端生命周期管理：attach / spawn / 探活 / 回收。

进程模型：

- 环境已注入 ``SAGE_LOCAL_AUTH_TOKEN`` + ``BACKEND_URL``（或
  ``PYTHON_BACKEND_PORT``）→ attach，不新建进程；
- 否则从 ``8765`` 起选空闲端口、生成进程内 token，spawn
  ``python -m backend.main`` 并轮询 ``/health``；
- 启动失败时抛出 :class:`ServerStartError`，附带日志尾部供 REPL 展示。

token 只通过子进程环境传递，不落盘、不打印；状态文件只含端口与 pid。
"""
from __future__ import annotations

import contextlib
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

<<<<<<< HEAD
from backend.cli.web import pick_port
=======
from backend.cli.web import _port_is_free, pick_port
from backend.config import backend_connect_host, backend_host
>>>>>>> origin/main

DEFAULT_PORT = 8765
PORT_SEARCH_ATTEMPTS = 10
DEFAULT_HEALTH_TIMEOUT = 30.0
HEALTH_POLL_INTERVAL = 0.25
LOG_TAIL_CHARS = 4000
STATE_SCHEMA = 1


@dataclass
class ServerHandle:
    """一个可用的后端连接。"""

    port: int
    token: str
    base_url: str
    pid: Optional[int] = None
    proc: Any = None
    log_path: Optional[Path] = None
    attached: bool = False


class ServerStartError(RuntimeError):
    """后端进程无法启动或未在限定时间内就绪。"""

    def __init__(self, message: str, *, log_tail: str = "") -> None:
        super().__init__(message)
        self.log_tail = log_tail


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _user_data_dir(environ: Mapping[str, str]) -> Path:
    value = environ.get("SAGE_USER_DATA_DIR")
    return Path(value) if value else Path.home() / ".sage"


def _port_from_url(url: str) -> int:
    parsed = urllib.parse.urlsplit(url)
    if parsed.port:
        return parsed.port
    return 443 if parsed.scheme == "https" else 80


def _tail(path: Path, limit: int = LOG_TAIL_CHARS) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    return data[-limit:].decode("utf-8", errors="replace").strip()


def probe_health(base_url: str, timeout: float = 1.0) -> bool:
    """``GET /health`` 返回 ``status == ok`` 视为就绪。"""
    try:
        with urllib.request.urlopen(base_url + "/health", timeout=timeout) as response:
            if getattr(response, "status", 200) != 200:
                return False
            payload = json.loads(response.read().decode("utf-8"))
            return isinstance(payload, dict) and payload.get("status") == "ok"
    except (OSError, ValueError, urllib.error.URLError):
        return False


class ServerManager:
    """管理 console 独占的 headless 后端进程。"""

    def __init__(
        self,
        *,
        environ: Optional[Mapping[str, str]] = None,
        python: Optional[str] = None,
        cwd: Optional[Path] = None,
        spawn: Optional[Callable[..., Any]] = None,
        health_probe: Optional[Callable[[str], bool]] = None,
        sleep: Optional[Callable[[float], None]] = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.environ: Dict[str, str] = dict(environ if environ is not None else os.environ)
        self.python = python or sys.executable
        self.cwd = Path(cwd) if cwd else _repo_root()
        self._spawn = spawn or subprocess.Popen
        self._health_probe = health_probe or probe_health
        self._sleep = sleep or time.sleep
        self._clock = clock or time.monotonic
        self.handle: Optional[ServerHandle] = None
        self._log_file: Any = None

    # ── attach ──────────────────────────────────────────────────────────

    def attach(
        self,
        *,
        base_url: Optional[str] = None,
        token: Optional[str] = None,
    ) -> Optional[ServerHandle]:
        """环境里已有凭据时 attach；否则返回 None。"""
        resolved_token = token or self.environ.get("SAGE_LOCAL_AUTH_TOKEN")
        if not resolved_token:
            return None
        resolved_base = base_url or self.environ.get("BACKEND_URL")
        if not resolved_base:
            port = self.environ.get("PYTHON_BACKEND_PORT")
            if port:
                resolved_base = f"http://127.0.0.1:{port}"
        if not resolved_base:
            return None
        resolved_base = resolved_base.rstrip("/")
        self.handle = ServerHandle(
            port=_port_from_url(resolved_base),
            token=resolved_token,
            base_url=resolved_base,
            attached=True,
        )
        return self.handle

    # ── start ───────────────────────────────────────────────────────────

    def start(
        self,
        *,
        port: Optional[int] = None,
        timeout: float = DEFAULT_HEALTH_TIMEOUT,
    ) -> ServerHandle:
        attached = self.attach()
        if attached is not None:
            return attached

        try:
            preferred = int(port or self.environ.get("PYTHON_BACKEND_PORT") or DEFAULT_PORT)
        except (TypeError, ValueError):
            preferred = DEFAULT_PORT
<<<<<<< HEAD
        chosen = pick_port(preferred, attempts=PORT_SEARCH_ATTEMPTS)
        token = secrets.token_urlsafe(32)
        base_url = f"http://127.0.0.1:{chosen}"
=======
        host = backend_host(self.environ)
        if host == "127.0.0.1":
            chosen = pick_port(preferred, attempts=PORT_SEARCH_ATTEMPTS)
        else:
            chosen = pick_port(
                preferred,
                is_free=lambda p: _port_is_free(p, host),
                attempts=PORT_SEARCH_ATTEMPTS,
            )
        token = secrets.token_urlsafe(32)
        base_url = f"http://{backend_connect_host(self.environ)}:{chosen}"
>>>>>>> origin/main

        user_data = _user_data_dir(self.environ)
        log_path = user_data / "logs" / "console-backend.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_file = open(log_path, "ab")  # noqa: PTH123,SIM115 — 子进程 stdout 需要真实 fd

        env = dict(self.environ)
        env["SAGE_LOCAL_AUTH_TOKEN"] = token
        env["PYTHON_BACKEND_PORT"] = str(chosen)
        env["BACKEND_URL"] = base_url
        env.setdefault("PYTHONUNBUFFERED", "1")

        try:
            proc = self._spawn(
                [self.python, "-m", "backend.main"],
                cwd=str(self.cwd),
                env=env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
        except OSError as exc:
            log_file.close()
            raise ServerStartError(f"无法启动后端进程：{exc}") from exc

        handle = ServerHandle(
            port=chosen,
            token=token,
            base_url=base_url,
            pid=getattr(proc, "pid", None),
            proc=proc,
            log_path=log_path,
        )
        deadline = self._clock() + timeout
        while self._clock() < deadline:
            code = proc.poll()
            if code is not None:
                log_file.close()
                raise ServerStartError(
                    f"后端进程提前退出（exit={code}）",
                    log_tail=_tail(log_path),
                )
            if self._health_probe(base_url):
                self.handle = handle
                self._log_file = log_file
                self._write_state(handle)
                return handle
            self._sleep(HEALTH_POLL_INTERVAL)

        log_file.close()
        self._terminate(proc)
        raise ServerStartError(
            f"后端未在 {timeout:.0f}s 内就绪", log_tail=_tail(log_path)
        )

    # ── stop ────────────────────────────────────────────────────────────

    def stop(self) -> None:
        handle = self.handle
        if handle is None:
            return
        if not handle.attached and handle.proc is not None:
            self._terminate(handle.proc)
        if self._log_file is not None:
            with contextlib.suppress(OSError):
                self._log_file.close()
            self._log_file = None
        # attach 模式下状态文件属于别的进程，不能删。
        if not handle.attached:
            with contextlib.suppress(OSError):
                self._state_path().unlink(missing_ok=True)
        self.handle = None

    @staticmethod
    def _terminate(proc: Any) -> None:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        except (OSError, ProcessLookupError, AttributeError):
            pass

    # ── state / client ──────────────────────────────────────────────────

    def _state_path(self) -> Path:
        return _user_data_dir(self.environ) / "console-server.json"

    def _write_state(self, handle: ServerHandle) -> None:
        payload = {
            "schema": STATE_SCHEMA,
            "port": handle.port,
            "pid": handle.pid,
            "started_at": datetime.now(timezone.utc).isoformat(),  # noqa: UP017 — datetime.UTC is Py 3.11+
            "log": str(handle.log_path) if handle.log_path else None,
        }
        path = self._state_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            # 状态文件只是观测辅助，失败不影响 REPL。
            pass

    def client(self) -> Any:
        from backend.cli.console_client import ConsoleClient

        handle = self.handle or self.attach()
        if handle is None:
            raise ServerStartError("后端尚未启动")
        return ConsoleClient(handle.base_url, handle.token)
