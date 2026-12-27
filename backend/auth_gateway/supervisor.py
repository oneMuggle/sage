"""每用户后端实例监管：端口分配、env 注入、spawn、探活、崩溃重启、停止回收。

隔离模型（计划 D3）：每账号一个独立 ``python -m backend.main`` 子进程。
传给实例的是**最小环境白名单**（PATH/HOME/LANG 等基础变量 + 显式共享配置键
SAGE_LOG_LEVEL/SAGE_LOG_TIMEZONE/SAGE_MINERU_BASE_URL/TIER/TIMEOUT_SECONDS，
可用 SAGE_GATEWAY_INSTANCE_ENV_PASSTHROUGH 追加），再显式注入独立
SAGE_USER_DATA_DIR / SAGE_DB_PATH / SAGE_LOCAL_AUTH_TOKEN /
SAGE_BACKEND_OWNERSHIP_TOKEN / PYTHON_BACKEND_PORT，并强制
SAGE_BACKEND_HOST=127.0.0.1、SAGE_WEB_MODE=1（宿主其它环境变量/凭据不进
实例）。实例令牌只存内存句柄、不落盘；健康探活经 ``/health/proof`` 校验
ownership token 与 pid（防本机端口抢占 TOCTOU）。
并发：全局锁只保护字典，每账号独立锁串行化同账号生命周期操作，跨账号互不
阻塞；健康结果缓存 ``HEALTH_CACHE_SECONDS`` 秒（进程失活仍每次 poll 检测）。
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.auth_gateway.store import GatewayStore
from backend.utils.sage_home import sage_home

logger = logging.getLogger(__name__)

DEFAULT_PORT_START = 8766
PORT_SEARCH_ATTEMPTS = 50
HEALTH_TIMEOUT = 30.0
HEALTH_POLL_INTERVAL = 0.25
HEALTH_CACHE_SECONDS = 5.0
STOP_GRACE_SECONDS = 5.0
MAX_RESTART_ATTEMPTS = 3
RESTART_BACKOFF_SECONDS = (1, 2, 5, 15, 60)

#: 传入实例的最小宿主环境白名单（跨平台基础运行变量）。
_ENV_PASSTHROUGH = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "TMPDIR",
    "TEMP",
    "TMP",
    "PYTHONPATH",
    "PYTHONUTF8",
    "PYTHONIOENCODING",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "SYSTEMDRIVE",
    "APPDATA",
    "LOCALAPPDATA",
    "USERPROFILE",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
)
#: 显式可透传的共享配置键（精确匹配；不含 SAGE_MINERU_API_KEY 等凭据类）。
#: 可用 SAGE_GATEWAY_INSTANCE_ENV_PASSTHROUGH=KEY1,KEY2 追加。
_ENV_PASSTHROUGH_EXTRA = (
    "SAGE_LOG_LEVEL",
    "SAGE_LOG_TIMEZONE",
    "SAGE_MINERU_BASE_URL",
    "SAGE_MINERU_TIER",
    "SAGE_MINERU_TIMEOUT_SECONDS",
)


class InstanceStartError(RuntimeError):
    """实例无法启动或不健康。"""


@dataclass(frozen=True)
class GatewaySettings:
    """网关运行配置（环境变量可覆盖，见 from_env）。"""

    data_root: Path
    db_path: Path
    audit_path: Path
    backend_cwd: Path
    python_executable: str
    port_start: int = DEFAULT_PORT_START
    health_timeout: float = HEALTH_TIMEOUT
    session_ttl_seconds: int = 7 * 24 * 3600
    cookie_secure: bool = True
    monitor_interval: float = 30.0
    extra_env_keys: Tuple[str, ...] = ()

    @classmethod
    def from_env(cls, env: Optional[Dict[str, str]] = None) -> GatewaySettings:
        env = os.environ if env is None else env
        root = Path(
            env.get("SAGE_GATEWAY_DATA_ROOT") or (sage_home(env) / "gateway")
        )
        repo_root = Path(__file__).resolve().parents[2]
        secure_raw = (env.get("SAGE_GATEWAY_COOKIE_SECURE") or "1").strip().lower()
        return cls(
            data_root=root,
            db_path=Path(env.get("SAGE_GATEWAY_DB") or str(root / "gateway.db")),
            audit_path=Path(env.get("SAGE_GATEWAY_AUDIT") or str(root / "audit.jsonl")),
            backend_cwd=Path(env.get("SAGE_GATEWAY_BACKEND_CWD") or str(repo_root)),
            python_executable=env.get("SAGE_GATEWAY_PYTHON") or sys.executable,
            port_start=int(env.get("SAGE_GATEWAY_PORT_START") or DEFAULT_PORT_START),
            health_timeout=float(
                env.get("SAGE_GATEWAY_HEALTH_TIMEOUT") or HEALTH_TIMEOUT
            ),
            session_ttl_seconds=int(
                env.get("SAGE_GATEWAY_SESSION_TTL") or 7 * 24 * 3600
            ),
            cookie_secure=secure_raw not in ("0", "false", "no", "off"),
            monitor_interval=float(env.get("SAGE_GATEWAY_MONITOR_INTERVAL") or 30.0),
            extra_env_keys=tuple(
                key.strip()
                for key in (
                    env.get("SAGE_GATEWAY_INSTANCE_ENV_PASSTHROUGH") or ""
                ).split(",")
                if key.strip()
            ),
        )


@dataclass
class InstanceHandle:
    """运行中实例的句柄（令牌仅存内存）。"""

    account_id: str
    port: int
    token: str
    pid: Optional[int]
    base_url: str
    data_dir: str
    db_path: str
    process: Any = None
    process_group_id: Optional[int] = None
    ownership_token: str = ""
    healthy_until: float = 0.0


def _port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _unwrap_process(spawned: Any) -> Any:
    """spawn_verified 返回 VerifiedProcess（包裹 Popen）；测试 seam 直接返回 proc。"""
    return getattr(spawned, "process", spawned)


class InstanceSupervisor:
    """实例生命周期（start / stop / ensure / restart / monitor）+ 端口/token 注入。"""

    def __init__(
        self,
        store: GatewayStore,
        settings: GatewaySettings,
        *,
        spawn: Optional[Callable[..., Any]] = None,
        health_probe: Optional[Callable[..., bool]] = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._store = store
        self._settings = settings
        self._spawn = spawn or self._default_spawn
        self._health_probe = health_probe or self._default_health_probe
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.RLock()
        self._ports_lock = threading.Lock()
        self._shutting_down = False
        self._account_locks: Dict[str, threading.RLock] = {}
        self._handles: Dict[str, InstanceHandle] = {}
        self._failures: Dict[str, int] = {}
        self._next_retry: Dict[str, float] = {}

    # ── 默认注入（测试可替换） ─────────────────────────────────────────

    @staticmethod
    def _default_spawn(argv: List[str], cwd: str, env: Dict[str, str]) -> Any:
        from backend.tools.subprocess_util import spawn_verified

        return spawn_verified(
            argv,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            extra_env=env,
        )

    @staticmethod
    def _default_health_probe(
        base_url: str, pid: Optional[int], ownership_token: str
    ) -> bool:
        """``/health/proof`` 身份校验：ownership token 命中且 pid 与本进程一致。

        不走环境代理（ProxyHandler({})），避免 HTTP_PROXY 劫持探活。
        """
        if pid is None or not ownership_token:
            return False
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(
            base_url + "/health/proof",
            headers={"X-Sage-Backend-Ownership": ownership_token},
        )
        try:
            with opener.open(request, timeout=1.0) as resp:
                if int(resp.status) != 200:
                    return False
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 — 探活绝不向上抛（含 HTTPException/超时）
            return False
        return (
            isinstance(payload, dict)
            and payload.get("status") == "ok"
            and payload.get("pid") == pid
        )

    # ── 辅助 ────────────────────────────────────────────────────────────

    @staticmethod
    def _instance_env(
        data_dir: Path,
        db_path: Path,
        port: int,
        token: str,
        ownership_token: str,
        extra_keys: Tuple[str, ...] = (),
        source_environ: Optional[Dict[str, str]] = None,
    ) -> Dict[str, str]:
        source = os.environ if source_environ is None else source_environ
        allowed = set(_ENV_PASSTHROUGH) | set(_ENV_PASSTHROUGH_EXTRA) | set(extra_keys)
        env: Dict[str, str] = {}
        for key, value in source.items():
            if key in allowed:
                env[key] = value
        env.update(
            {
                "SAGE_USER_DATA_DIR": str(data_dir),
                "SAGE_DB_PATH": str(db_path),
                "SAGE_LOCAL_AUTH_TOKEN": token,
                "SAGE_BACKEND_OWNERSHIP_TOKEN": ownership_token,
                "PYTHON_BACKEND_PORT": str(port),
                "SAGE_BACKEND_HOST": "127.0.0.1",
                "SAGE_WEB_MODE": "1",
            }
        )
        return env

    def _account_lock(self, account_id: str) -> threading.RLock:
        with self._lock:
            lock = self._account_locks.get(account_id)
            if lock is None:
                lock = threading.RLock()
                self._account_locks[account_id] = lock
            return lock

    def _allocate_port(self, account_id: str) -> int:
        """分配端口：调用方必须持有 ``self._ports_lock``（与登记同临界区）。"""
        reserved = {
            row["port"]
            for row in self._store.list_instances()
            if row["account_id"] != account_id
        }
        start = self._settings.port_start
        for port in range(start, start + PORT_SEARCH_ATTEMPTS):
            if port in reserved:
                continue
            if _port_free(port):
                return port
        raise InstanceStartError("没有可用端口可分配给用户实例")

    @staticmethod
    def _poll(handle: InstanceHandle) -> Optional[int]:
        proc = _unwrap_process(handle.process)
        if proc is None:
            return None
        try:
            return proc.poll()
        except Exception:  # noqa: BLE001 — 探活异常按已退出处理
            return -1

    def _alive(self, handle: InstanceHandle) -> bool:
        return self._poll(handle) is None

    def _healthy(self, handle: InstanceHandle) -> bool:
        if not self._alive(handle):
            return False
        now = self._clock()
        if handle.healthy_until >= now:
            return True
        if self._health_probe(handle.base_url, handle.pid, handle.ownership_token):
            handle.healthy_until = now + HEALTH_CACHE_SECONDS
            return True
        return False

    def _terminate(self, handle: Optional[InstanceHandle]) -> None:
        if handle is None:
            return
        proc = _unwrap_process(handle.process)
        if proc is None:
            return
        if handle.process_group_id is not None:
            pgid = handle.process_group_id
            if os.name != "nt":
                with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                    os.killpg(pgid, signal.SIGTERM)
                deadline = time.monotonic() + STOP_GRACE_SECONDS
                while time.monotonic() < deadline:
                    if self._poll(handle) is not None:
                        break
                    time.sleep(0.05)
                # 无论 leader 是否已退出，都对该进程组补一次 SIGKILL 清掉孙进程
                with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
                    os.killpg(pgid, signal.SIGKILL)
            from backend.tools.subprocess_util import kill_process_tree

            killed = kill_process_tree(proc, process_group_id=pgid)
            if not killed:
                logger.warning(
                    "gateway instance %s 进程组终止未确认（保持 fail-closed）",
                    handle.account_id,
                )
            return
        fallback_errors = (OSError, subprocess.TimeoutExpired, AttributeError)
        try:
            proc.terminate()
            proc.wait(timeout=STOP_GRACE_SECONDS)
            return
        except fallback_errors:
            pass
        try:
            proc.kill()
            proc.wait(timeout=STOP_GRACE_SECONDS)
        except fallback_errors:
            pass

    def _fail(self, account_id: str) -> None:
        with self._lock:
            count = self._failures.get(account_id, 0) + 1
            self._failures[account_id] = count
            delay = RESTART_BACKOFF_SECONDS[
                min(count - 1, len(RESTART_BACKOFF_SECONDS) - 1)
            ]
            self._next_retry[account_id] = self._clock() + delay
        state = "failed" if count >= MAX_RESTART_ATTEMPTS else "running"
        self._store.update_instance(account_id, state=state, pid=None)
        logger.warning(
            "gateway instance %s failed (%d/%d), retry after %ss",
            account_id,
            count,
            MAX_RESTART_ATTEMPTS,
            delay,
        )

    # ── 公共 API ────────────────────────────────────────────────────────

    def register_instance(self, account_id: str) -> Dict[str, Any]:
        """登记（或返回）实例行：分配端口与默认数据目录，不启动进程。"""
        with self._account_lock(account_id):
            row = self._store.get_instance(account_id)
            if row is not None:
                return row
            data_dir = self._settings.data_root / "users" / account_id
            db_path = data_dir / "sage.db"
            data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            with contextlib.suppress(OSError):
                data_dir.chmod(0o700)
            with self._ports_lock:
                row = self._store.get_instance(account_id)
                if row is not None:
                    return row
                port = self._allocate_port(account_id)
                return self._store.upsert_instance(
                    account_id,
                    port=port,
                    data_dir=str(data_dir),
                    db_path=str(db_path),
                    state="stopped",
                    now=int(self._clock()),
                )

    def start_instance(
        self, account_id: str, *, reset_failures: bool = False
    ) -> InstanceHandle:
        with self._account_lock(account_id):
            account = self._store.get_account(account_id)
            if account is None or account["disabled"]:
                raise InstanceStartError("账号不存在或已禁用，拒绝启动实例")
            with self._lock:
                if self._shutting_down:
                    raise InstanceStartError("网关正在停止，拒绝启动新实例")
            if reset_failures:
                with self._lock:
                    self._failures.pop(account_id, None)
                    self._next_retry.pop(account_id, None)
            with self._lock:
                existing_handle = self._handles.get(account_id)
            if existing_handle is not None:
                if self._alive(existing_handle):
                    return existing_handle
                self._terminate(existing_handle)
                with self._lock:
                    self._handles.pop(account_id, None)
            row = self._store.get_instance(account_id)
            if row is not None and row["state"] == "failed" and not reset_failures:
                raise InstanceStartError("实例处于 failed 状态，需管理员显式重启")
            now = self._clock()
            with self._lock:
                retry_at = self._next_retry.get(account_id)
                failures = self._failures.get(account_id, 0)
            if retry_at is not None and now < retry_at:
                raise InstanceStartError(
                    f"实例退避中（第 {failures} 次失败，{int(retry_at - now) + 1}s 后重试）"
                )
            if row is None:
                # 端口分配与登记预留同一临界区（_ports_lock），防跨账号同端口竞态
                data_dir = self._settings.data_root / "users" / account_id
                db_path = data_dir / "sage.db"
                data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                with contextlib.suppress(OSError):
                    data_dir.chmod(0o700)
                with self._ports_lock:
                    row = self._store.get_instance(account_id)
                    if row is None:
                        port = self._allocate_port(account_id)
                        row = self._store.upsert_instance(
                            account_id,
                            port=port,
                            data_dir=str(data_dir),
                            db_path=str(db_path),
                            state="starting",
                            pid=None,
                            now=int(now),
                        )
            data_dir = Path(row["data_dir"])
            db_path = Path(row["db_path"])
            port = int(row["port"])
            data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            with contextlib.suppress(OSError):
                data_dir.chmod(0o700)
            if not _port_free(port):
                self._fail(account_id)
                raise InstanceStartError(
                    f"端口 {port} 被占用（可能是上次异常退出的残留实例），请先清理"
                )
            token = secrets.token_urlsafe(32)
            ownership_token = secrets.token_urlsafe(32)
            self._store.upsert_instance(
                account_id,
                port=port,
                data_dir=str(data_dir),
                db_path=str(db_path),
                state="starting",
                pid=None,
                now=int(now),
            )
            argv = [self._settings.python_executable, "-m", "backend.main"]
            env = self._instance_env(
                data_dir,
                db_path,
                port,
                token,
                ownership_token,
                extra_keys=self._settings.extra_env_keys,
            )
            try:
                spawned = self._spawn(argv, str(self._settings.backend_cwd), env)
            except OSError as exc:
                self._fail(account_id)
                raise InstanceStartError(f"无法启动实例进程: {exc}") from exc
            handle = InstanceHandle(
                account_id=account_id,
                port=port,
                token=token,
                pid=getattr(_unwrap_process(spawned), "pid", None),
                base_url=f"http://127.0.0.1:{port}",
                data_dir=str(data_dir),
                db_path=str(db_path),
                process=spawned,
                process_group_id=getattr(spawned, "process_group_id", None),
                ownership_token=ownership_token,
            )
            failed = False
            try:
                deadline = now + self._settings.health_timeout
                while self._clock() < deadline:
                    if self._poll(handle) is not None:
                        failed = True
                        self._fail(account_id)
                        raise InstanceStartError("实例进程提前退出")
                    if self._health_probe(
                        handle.base_url, handle.pid, handle.ownership_token
                    ):
                        with self._lock:
                            if self._shutting_down:
                                raise InstanceStartError("网关正在停止，取消实例启动")
                        handle.healthy_until = self._clock() + HEALTH_CACHE_SECONDS
                        with self._lock:
                            self._handles[account_id] = handle
                            self._failures.pop(account_id, None)
                            self._next_retry.pop(account_id, None)
                        finished = int(self._clock())
                        self._store.update_instance(
                            account_id,
                            state="running",
                            pid=handle.pid,
                            started_at=finished,
                            last_health=finished,
                        )
                        return handle
                    self._sleep(HEALTH_POLL_INTERVAL)
                failed = True
                self._fail(account_id)
                raise InstanceStartError("实例未在超时内就绪")
            except BaseException:
                # 任意异常路径都回收已 spawn 的子进程，避免孤儿进程
                self._terminate(handle)
                if not failed:
                    self._fail(account_id)
                raise

    def ensure_running(self, account_id: str) -> InstanceHandle:
        """取健康实例；失联实例先记一次失败（受退避约束）再尝试拉起。"""
        with self._account_lock(account_id):
            with self._lock:
                handle = self._handles.get(account_id)
            if handle is not None:
                if self._healthy(handle):
                    return handle
                self._terminate(handle)
                with self._lock:
                    self._handles.pop(account_id, None)
                self._fail(account_id)
            return self.start_instance(account_id)

    def restart_instance(self, account_id: str) -> InstanceHandle:
        """管理员显式重启：清空失败计数与 failed 状态后重新拉起。"""
        with self._account_lock(account_id):
            with self._lock:
                handle = self._handles.pop(account_id, None)
                self._failures.pop(account_id, None)
                self._next_retry.pop(account_id, None)
            self._terminate(handle)
            row = self._store.get_instance(account_id)
            if row is not None and row["state"] == "failed":
                self._store.update_instance(account_id, state="stopped", pid=None)
            return self.start_instance(account_id, reset_failures=True)

    def stop_instance(self, account_id: str) -> bool:
        with self._account_lock(account_id):
            with self._lock:
                handle = self._handles.pop(account_id, None)
                self._failures.pop(account_id, None)
                self._next_retry.pop(account_id, None)
            self._terminate(handle)
            row = self._store.get_instance(account_id)
            if row is None:
                return False
            self._store.update_instance(account_id, state="stopped", pid=None)
            return True

    def monitor_once(self) -> Dict[str, str]:
        """巡检：停用禁用账号的实例；对应运行的失联实例按退避重拉。"""
        outcome: Dict[str, str] = {}
        with self._lock:
            if self._shutting_down:
                return outcome
        for row in self._store.list_instances():
            account_id = row["account_id"]
            with self._account_lock(account_id):
                latest = self._store.get_instance(account_id) or row
                account = self._store.get_account(account_id)
                if account is None or account["disabled"]:
                    if latest["state"] != "stopped" or self._handle_present(account_id):
                        self.stop_instance(account_id)
                        outcome[account_id] = "stopped_disabled"
                    continue
                with self._lock:
                    has_handle = account_id in self._handles
                    retry_at = self._next_retry.get(account_id, 0.0)
                if has_handle:
                    continue
                if latest["state"] != "running":
                    continue
                if self._clock() < retry_at:
                    outcome[account_id] = "backoff"
                    continue
                try:
                    self.start_instance(account_id)
                    outcome[account_id] = "started"
                except InstanceStartError as exc:
                    outcome[account_id] = f"error: {exc}"
        return outcome

    def _handle_present(self, account_id: str) -> bool:
        with self._lock:
            return account_id in self._handles

    def handle_for(self, account_id: str) -> Optional[InstanceHandle]:
        with self._lock:
            return self._handles.get(account_id)

    def shutdown(self) -> None:
        """网关退出时回收全部实例（置停机标志阻止新启动；二次扫描兜底竞态）。"""
        with self._lock:
            self._shutting_down = True
            account_ids = list(self._handles)
        for account_id in account_ids:
            self.stop_instance(account_id)
        with self._lock:
            leftover = list(self._handles)
        for account_id in leftover:
            self.stop_instance(account_id)


__all__ = [
    "GatewaySettings",
    "InstanceHandle",
    "InstanceStartError",
    "InstanceSupervisor",
]
