"""Sage 认证网关 FastAPI 应用（M2）：登录/会话、账号管理、实例反向代理。

浏览器只与网关交互：登录换 HttpOnly 会话 Cookie；其余请求由网关验证会话后
反向代理到该账号的独立后端实例，并注入实例的
``X-Sage-Local-Authorization``（实例 SAGE_LOCAL_AUTH_TOKEN 永不下发给
浏览器）。反代客户端 ``trust_env=False``（不读 HTTP(S)_PROXY 环境变量，
防实例令牌被环境代理截获）。安全要点见 docs/technical/238-gateway-auth-isolation.md。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
import urllib.parse
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from backend.utils.py_compat import to_thread
from backend.auth_gateway.auth import (
    AuditLog,
    LocalAccountProvider,
    hash_password,
    issue_session,
    resolve_session,
    session_id_for_token,
)
from backend.auth_gateway.store import DuplicateUsernameError, GatewayStore
from backend.auth_gateway.supervisor import (
    GatewaySettings,
    InstanceStartError,
    InstanceSupervisor,
)

logger = logging.getLogger(__name__)

SESSION_COOKIE = "sage_gateway_session"
_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_PROXY_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
_MAX_PASSWORD_LEN = 256


class LoginBody(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=_MAX_PASSWORD_LEN)


class AccountCreateBody(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=_MAX_PASSWORD_LEN)
    display_name: Optional[str] = None
    role: str = "user"


class AccountPatchBody(BaseModel):
    disabled: Optional[bool] = None
    display_name: Optional[str] = None
    role: Optional[str] = None


class PasswordBody(BaseModel):
    password: str = Field(max_length=_MAX_PASSWORD_LEN)


class _LoginThrottle:
    """登录限速（进程内）：用户+IP 与 IP 双层失败窗口 + IP 尝试上限。

    - 同 (用户名, IP) 5 分钟内 5 次失败 → 锁 5 分钟；
    - 同 IP 5 分钟内 20 次失败（跨用户名喷洒/轮换用户名）→ 锁 IP 5 分钟；
    - 同 IP 5 分钟内 60 次尝试（含成功）→ 锁 IP，限制 scrypt CPU 放大；
    - 表容量上限 + 过期裁剪防内存灌爆；节流审计 60s 一条。
    """

    MAX_FAILURES_PER_USER = 5
    MAX_FAILURES_PER_IP = 20
    MAX_ATTEMPTS_PER_IP = 60
    WINDOW_SECONDS = 300.0
    LOCK_SECONDS = 300.0
    AUDIT_INTERVAL = 60.0
    MAX_KEYS = 10_000

    def __init__(self, clock=time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._attempts: Dict[str, List[float]] = {}
        self._failures_user: Dict[str, List[float]] = {}
        self._failures_ip: Dict[str, List[float]] = {}
        self._locked_until: Dict[str, float] = {}
        self._audit_mark: Dict[str, float] = {}

    @staticmethod
    def _user_key(username: str, ip: str) -> str:
        return f"{(username or '').strip().lower()}|{ip}"

    @staticmethod
    def _prune_map(
        mapping: Dict[str, List[float]], now: float, window: float
    ) -> None:
        for key in list(mapping):
            latest = [ts for ts in mapping[key] if now - ts < window]
            if latest:
                mapping[key] = latest
            else:
                mapping.pop(key, None)

    def _prune(self, now: float) -> None:
        for mapping in (self._attempts, self._failures_user, self._failures_ip):
            self._prune_map(mapping, now, self.WINDOW_SECONDS)
        for key in [k for k, until in self._locked_until.items() if until <= now]:
            self._locked_until.pop(key, None)
        for key in [
            k for k, ts in self._audit_mark.items() if now - ts > 2 * self.AUDIT_INTERVAL
        ]:
            self._audit_mark.pop(key, None)
        for mapping in (self._attempts, self._failures_user, self._failures_ip):
            if len(mapping) > self.MAX_KEYS:
                ordered = sorted(
                    mapping.items(), key=lambda kv: max(kv[1]) if kv[1] else 0.0
                )
                for key, _val in ordered[: len(mapping) - self.MAX_KEYS]:
                    mapping.pop(key, None)
        if len(self._locked_until) > self.MAX_KEYS:
            ordered = sorted(self._locked_until.items(), key=lambda kv: kv[1])
            for key, _val in ordered[: len(self._locked_until) - self.MAX_KEYS]:
                self._locked_until.pop(key, None)

    def begin_attempt(self, username: str, ip: str) -> bool:
        """原子检查锁定并计入一次尝试；未锁返回 True 表示放行本次认证。"""
        now = self._clock()
        user_lock = "u:" + self._user_key(username, ip)
        ip_lock = "i:" + (ip or "")
        with self._lock:
            self._prune(now)
            if self._locked_until.get(user_lock, 0.0) > now:
                return False
            if self._locked_until.get(ip_lock, 0.0) > now:
                return False
            attempts = self._attempts.setdefault(ip or "", [])
            attempts.append(now)
            if len(attempts) > self.MAX_ATTEMPTS_PER_IP:
                self._locked_until[ip_lock] = now + self.LOCK_SECONDS
                return False
            return True

    def record_failure(self, username: str, ip: str) -> None:
        now = self._clock()
        user_key = self._user_key(username, ip)
        ip_key = ip or ""
        with self._lock:
            self._prune(now)
            failures_user = self._failures_user.setdefault(user_key, [])
            failures_user.append(now)
            if len(failures_user) >= self.MAX_FAILURES_PER_USER:
                self._locked_until["u:" + user_key] = now + self.LOCK_SECONDS
                self._failures_user[user_key] = []
            failures_ip = self._failures_ip.setdefault(ip_key, [])
            failures_ip.append(now)
            if len(failures_ip) >= self.MAX_FAILURES_PER_IP:
                self._locked_until["i:" + ip_key] = now + self.LOCK_SECONDS
                self._failures_ip[ip_key] = []

    def record_success(self, username: str, ip: str) -> None:
        user_key = self._user_key(username, ip)
        with self._lock:
            self._failures_user.pop(user_key, None)
            self._locked_until.pop("u:" + user_key, None)

    def throttle_audit_due(self, username: str, ip: str) -> bool:
        key = self._user_key(username, ip)
        now = self._clock()
        with self._lock:
            if now - self._audit_mark.get(key, 0.0) < self.AUDIT_INTERVAL:
                return False
            self._audit_mark[key] = now
            return True


def _public_account(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row.get("display_name"),
        "role": row.get("role", "user"),
        "disabled": bool(row.get("disabled", 0)),
        "created_at": row.get("created_at"),
    }


async def _monitor_loop(supervisor: InstanceSupervisor, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await to_thread(supervisor.monitor_once)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — 巡检失败不终止循环
            logger.exception("gateway monitor cycle failed")


def create_app(
    *,
    store: Optional[GatewayStore] = None,
    supervisor: Optional[InstanceSupervisor] = None,
    settings: Optional[GatewaySettings] = None,
    provider: Optional[LocalAccountProvider] = None,
    audit: Optional[AuditLog] = None,
) -> FastAPI:
    settings = settings or GatewaySettings.from_env()
    store = store or GatewayStore(settings.db_path)
    supervisor = supervisor or InstanceSupervisor(store, settings)
    provider = provider or LocalAccountProvider(store)
    audit = audit or AuditLog(settings.audit_path)
    throttle = _LoginThrottle()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        store.purge_expired_sessions(int(time.time()))
        monitor_task: Optional[asyncio.Task] = None
        if settings.monitor_interval > 0:
            monitor_task = asyncio.create_task(
                _monitor_loop(supervisor, settings.monitor_interval)
            )
        try:
            yield
        finally:
            if monitor_task is not None:
                monitor_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await monitor_task
            await to_thread(supervisor.shutdown)

    app = FastAPI(title="Sage Gateway", version="1.0.0", lifespan=lifespan)
    app.state.store = store
    app.state.supervisor = supervisor
    app.state.settings = settings
    app.state.provider = provider
    app.state.audit = audit
    app.state.throttle = throttle

    def _client_ip(request: Request) -> str:
        # 不信任客户端可伪造的 X-Forwarded-For 最左值；反代场景由 uvicorn
        # --proxy-headers（forwarded_allow_ips 限定代理）改写 client.host。
        return request.client.host if request.client else ""

    def _origin_allowed(request: Request) -> bool:
        """Origin 守卫：无 Origin（同源/非浏览器）放行；存在则须与 Host 精确一致。

        拒绝 ``Origin: null``、非法 scheme 与缺失 Host；比较前统一小写。
        """
        origin = request.headers.get("origin")
        if origin is None:
            return True
        stripped = origin.strip()
        if not stripped or stripped.lower() == "null":
            return False
        parsed = urllib.parse.urlsplit(stripped)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return False
        host = (request.headers.get("host") or "").strip().lower()
        if not host:
            host = request.url.netloc.lower()
        return bool(host) and parsed.netloc.lower() == host

    def _reject_foreign_origin(request: Request) -> Optional[JSONResponse]:
        if _origin_allowed(request):
            return None
        return JSONResponse(
            status_code=403, content={"detail": "forbidden_origin"}
        )

    def _current_auth(request: Request) -> Optional[tuple]:
        return resolve_session(store, request.cookies.get(SESSION_COOKIE))

    def _require_admin(request: Request) -> Dict[str, Any]:
        resolved = _current_auth(request)
        if resolved is None:
            raise HTTPException(status_code=401, detail="未登录或会话已过期")
        account = resolved[1]
        if account.get("role") != "admin":
            raise HTTPException(status_code=403, detail="需要管理员权限")
        return account

    # ── 认证 ────────────────────────────────────────────────────────────

    @app.post("/api/v1/auth/login")
    def login(body: LoginBody, request: Request, response: Response) -> Any:
        forbidden = _reject_foreign_origin(request)
        if forbidden is not None:
            return forbidden
        ip = _client_ip(request)
        username = body.username.strip()
        if not throttle.begin_attempt(username, ip):
            if throttle.throttle_audit_due(username, ip):
                audit.record("login.throttled", username=username, ip=ip)
            raise HTTPException(
                status_code=429, detail="登录尝试过于频繁，请稍后再试"
            )
        account = provider.authenticate(username, body.password)
        if account is None:
            throttle.record_failure(username, ip)
            audit.record("login.failed", username=username, ip=ip)
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        throttle.record_success(username, ip)
        token, _session = issue_session(
            store, account["id"], ttl=settings.session_ttl_seconds
        )
        response.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=settings.session_ttl_seconds,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="lax",
            path="/",
        )
        audit.record("login.succeeded", username=account["username"], ip=ip)
        return {"ok": True, "account": _public_account(account)}

    @app.post("/api/v1/auth/logout")
    def logout(request: Request, response: Response) -> Any:
        forbidden = _reject_foreign_origin(request)
        if forbidden is not None:
            return forbidden
        token = request.cookies.get(SESSION_COOKIE)
        if token:
            store.delete_session(session_id_for_token(token))
            audit.record("logout", ip=_client_ip(request))
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/v1/auth/me")
    def me(request: Request) -> Dict[str, Any]:
        resolved = _current_auth(request)
        if resolved is None:
            raise HTTPException(status_code=401, detail="未登录或会话已过期")
        return {"account": _public_account(resolved[1])}

    # ── 账号管理（admin） ───────────────────────────────────────────────

    @app.get("/api/v1/admin/accounts")
    def admin_list_accounts(
        _admin: Dict[str, Any] = Depends(_require_admin),
    ) -> Dict[str, Any]:
        return {"accounts": store.list_accounts()}

    @app.post("/api/v1/admin/accounts", status_code=201)
    def admin_create_account(
        body: AccountCreateBody,
        request: Request,
        _admin: Dict[str, Any] = Depends(_require_admin),
    ) -> Any:
        forbidden = _reject_foreign_origin(request)
        if forbidden is not None:
            return forbidden
        try:
            password_hash = hash_password(body.password)
            account = store.create_account(
                body.username,
                password_hash,
                display_name=body.display_name,
                role=body.role,
            )
        except DuplicateUsernameError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        audit.record(
            "account.created",
            username=account["username"],
            role=account["role"],
            by=_admin["username"],
            ip=_client_ip(request),
        )
        return {"ok": True, "account": account}

    @app.patch("/api/v1/admin/accounts/{account_id}")
    def admin_patch_account(
        account_id: str,
        body: AccountPatchBody,
        request: Request,
        _admin: Dict[str, Any] = Depends(_require_admin),
    ) -> Any:
        forbidden = _reject_foreign_origin(request)
        if forbidden is not None:
            return forbidden
        existing = store.get_account(account_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="账号不存在")
        if account_id == _admin["id"] and body.disabled:
            raise HTTPException(
                status_code=400, detail="不能禁用当前登录的管理员账号"
            )
        try:
            account = store.update_account(
                account_id,
                disabled=body.disabled,
                display_name=body.display_name,
                role=body.role,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if body.disabled:
            store.delete_sessions_for_account(account_id)
            supervisor.stop_instance(account_id)
        audit.record(
            "account.updated",
            username=existing["username"],
            by=_admin["username"],
            disabled=body.disabled,
            role=body.role,
            ip=_client_ip(request),
        )
        return {"ok": True, "account": account}

    @app.post("/api/v1/admin/accounts/{account_id}/password")
    def admin_reset_password(
        account_id: str,
        body: PasswordBody,
        request: Request,
        _admin: Dict[str, Any] = Depends(_require_admin),
    ) -> Any:
        forbidden = _reject_foreign_origin(request)
        if forbidden is not None:
            return forbidden
        existing = store.get_account(account_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="账号不存在")
        try:
            password_hash = hash_password(body.password)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        store.set_password_hash(account_id, password_hash)
        store.delete_sessions_for_account(account_id)
        audit.record(
            "account.password_reset",
            username=existing["username"],
            by=_admin["username"],
            ip=_client_ip(request),
        )
        return {"ok": True}

    @app.post("/api/v1/admin/accounts/{account_id}/restart-instance")
    async def admin_restart_instance(
        account_id: str,
        request: Request,
        _admin: Dict[str, Any] = Depends(_require_admin),
    ) -> Any:
        forbidden = _reject_foreign_origin(request)
        if forbidden is not None:
            return forbidden
        existing = store.get_account_row(account_id)
        if existing is None:
            raise HTTPException(status_code=404, detail="账号不存在")
        if existing["disabled"]:
            raise HTTPException(status_code=400, detail="账号已禁用，不能启动实例")
        try:
            handle = await to_thread(supervisor.restart_instance, account_id)
        except InstanceStartError as exc:
            raise HTTPException(
                status_code=503, detail=f"实例重启失败: {exc}"
            ) from None
        audit.record(
            "account.instance_restarted",
            username=existing["username"],
            by=_admin["username"],
            ip=_client_ip(request),
        )
        return {"ok": True, "port": handle.port}

    # ── 实例反向代理（兜底路由，必须在具体路由之后注册） ─────────────────

    @app.api_route("/{full_path:path}", methods=_PROXY_METHODS)
    async def proxy(full_path: str, request: Request) -> Response:  # noqa: PLR0911 — 逐项安全守卫早退
        # 非安全方法补 Origin 守卫（SameSite=Lax 对同注册域子域不足以防 CSRF）。
        if request.method in _UNSAFE_METHODS and not _origin_allowed(request):
            return JSONResponse(
                status_code=403, content={"detail": "forbidden_origin"}
            )
        raw_path = request.scope.get("raw_path")
        if isinstance(raw_path, (bytes, bytearray)) and raw_path:  # noqa: UP038 — py38 兼容扫描要求
            # ASGI raw_path 可能包含查询串（Starlette TestClient 行为）：按 ? 剥离
            path_part = bytes(raw_path).split(b"?", 1)[0].decode("latin-1")
        else:
            path_part = "/" + urllib.parse.quote(full_path, safe="/")
        if not path_part.startswith("/"):
            path_part = "/" + path_part
        if (
            "\\" in path_part
            or any(ord(ch) < 0x20 for ch in path_part)
            or ".." in full_path.split("/")
        ):
            return JSONResponse(status_code=400, content={"detail": "非法路径"})
        # 会话解析与实例拉起是阻塞调用（SQLite 短连接 / 子进程 spawn+探活），
        # 必须卸载到线程池，避免卡住网关的 asyncio 事件循环。
        resolved = await to_thread(_current_auth, request)
        if resolved is None:
            return JSONResponse(
                status_code=401, content={"detail": "未登录或会话已过期"}
            )
        account = resolved[1]
        try:
            handle = await to_thread(supervisor.ensure_running, account["id"])
        except InstanceStartError as exc:
            logger.warning(
                "gateway: instance unavailable account=%s: %s", account["id"], exc
            )
            return JSONResponse(
                status_code=503, content={"detail": f"用户实例暂不可用: {exc}"}
            )
        upstream_url = handle.base_url + path_part
        if request.url.query:
            upstream_url += "?" + request.url.query
        connection_tokens = {
            token.strip().lower()
            for token in (request.headers.get("connection") or "").split(",")
            if token.strip()
        }
        skip_headers = _HOP_BY_HOP | connection_tokens | {
            "host",
            "cookie",
            "content-length",
            "x-sage-local-authorization",
        }
        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower() not in skip_headers
        }
        headers["X-Sage-Local-Authorization"] = f"Bearer {handle.token}"
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=None, write=None, pool=5.0),
            follow_redirects=False,
            trust_env=False,
        )
        has_body = (
            request.headers.get("content-length") not in (None, "0")
            or "transfer-encoding" in {key.lower() for key in request.headers}
        )
        try:
            upstream_request = client.build_request(
                request.method,
                upstream_url,
                headers=headers,
                content=request.stream() if has_body else None,
            )
            upstream_response = await client.send(upstream_request, stream=True)
        except httpx.HTTPError as exc:
            await client.aclose()
            logger.warning(
                "gateway: upstream request failed account=%s: %s", account["id"], exc
            )
            return JSONResponse(
                status_code=502,
                content={"detail": f"上游实例请求失败: {type(exc).__name__}"},
            )
        except (httpx.InvalidURL, ValueError):
            await client.aclose()
            return JSONResponse(status_code=400, content={"detail": "非法上游地址"})
        except BaseException:
            await client.aclose()
            raise
        response_headers = {
            key: value
            for key, value in upstream_response.headers.items()
            if key.lower() not in _HOP_BY_HOP
            and key.lower() not in ("content-length", "set-cookie")
        }

        async def _stream_body() -> AsyncIterator[bytes]:
            try:
                async for chunk in upstream_response.aiter_raw():
                    yield chunk
            finally:
                await upstream_response.aclose()
                await client.aclose()

        return StreamingResponse(
            _stream_body(),
            status_code=upstream_response.status_code,
            headers=response_headers,
        )

    return app


__all__ = ["SESSION_COOKIE", "create_app"]
