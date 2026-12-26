"""Process-local capability authentication for the desktop backend.

The backend only listens on loopback, but loopback is not an authorization
boundary: another local process can still call the HTTP API.  The Electron
supervisor passes a per-process capability in ``SAGE_LOCAL_AUTH_TOKEN``.
Standalone/dev launches without that variable get a fresh random capability;
the value is never returned by an API endpoint or written to logs.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from typing import Optional

from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.config import is_web_mode

_TOKEN_ENV = "SAGE_LOCAL_AUTH_TOKEN"
_PLACEHOLDER_TOKEN_PREFIX = "change-me"
_OWNERSHIP_TOKEN_ENV = "SAGE_BACKEND_OWNERSHIP_TOKEN"
_OWNERSHIP_HEADER = "x-sage-backend-ownership"
_TOKEN_BYTES = 32
_PUBLIC_PATHS = frozenset(
    {
        "/health",
        "/health/proof",
        # /health/ready 刻意不在白名单：其 detail 含逐模块错误原文（命令路径、
        # 磁盘余量等），必须与其它 API 一样带本地授权头（Electron 主进程轮询
        # 时注入 X-Sage-Local-Authorization）。
        "/api/v1/scheduled/health",
        # Browser-extension I/O cannot carry the Electron-injected capability
        # (the extension lives in the user's daily browser).  These exact
        # paths authenticate with a per-device token; pairing uses a
        # single-use code from an authenticated settings endpoint.  Keep this
        # list explicit so a future route added under the same prefix stays
        # protected by default.
        "/api/v1/web-access/extension/pair",
        "/api/v1/web-access/extension/poll",
        "/api/v1/web-access/extension/result",
        "/api/v1/web-access/extension/detach",
        "/api/v1/web-access/extension/sync-session",
    }
)
_local_auth_token: Optional[str] = None


def ownership_health_proof(token: str, build_id: str, generation: int, pid: int) -> str:
    """Return a non-reversible proof binding health to the supervisor token."""
    message = f"sage-health-v1:{build_id}:{generation}:{pid}".encode()
    return hmac.new(token.encode(), message, hashlib.sha256).hexdigest()


def is_ownership_health_valid(request: Request) -> bool:
    """Validate the supervisor-only ownership probe capability."""
    expected = os.environ.get(_OWNERSHIP_TOKEN_ENV)
    supplied = request.headers.get(_OWNERSHIP_HEADER)
    return bool(expected and supplied and hmac.compare_digest(supplied, expected))


def initialize_local_auth_token() -> str:
    """Read the injected capability or create one for this backend process."""
    global _local_auth_token
    configured = os.environ.get(_TOKEN_ENV)
    if configured:
        if configured.strip().lower().startswith(_PLACEHOLDER_TOKEN_PREFIX):
            raise RuntimeError(
                "SAGE_LOCAL_AUTH_TOKEN 仍是部署模板占位值（change-me…）："
                "请在 /etc/sage/sage.env 替换为强随机令牌后重启"
            )
        _local_auth_token = configured
    elif not _local_auth_token:
        _local_auth_token = secrets.token_urlsafe(_TOKEN_BYTES)
    return _local_auth_token


def get_local_auth_token() -> str:
    """Return the process capability, initializing it for test/dev imports."""
    return _local_auth_token or initialize_local_auth_token()


def is_local_auth_valid(request: Request) -> bool:
    """Return whether the selected local-auth header carries the capability.

    ``Authorization`` is the canonical header.  When it is present (including
    an explicitly empty value), do not fall back to the compatibility header;
    otherwise a client could not reliably clear inherited credentials.
    """
    expected = get_local_auth_token()
    authorization = request.headers.get("authorization")
    compatibility = request.headers.get("x-sage-local-authorization", "")
    # LLM proxy requests legitimately carry the provider's Authorization API key.
    # Electron's capability header remains the local authentication authority for
    # this route, without exposing the provider key to the local-auth parser.
    # Accept both the canonical /api/v1/llm/ prefix and the legacy /api/v1/llm-proxy/
    # prefix (some renderer code historically used the latter).
    _LLM_PROXY_PREFIXES = ("/api/v1/llm/", "/api/v1/llm-proxy/")
    if (any(request.url.path.startswith(p) for p in _LLM_PROXY_PREFIXES) and compatibility) or authorization is None:
        authorization = compatibility

    scheme, separator, supplied = authorization.partition(" ")
    if (
        separator
        and scheme.lower() == "bearer"
        and supplied
        and hmac.compare_digest(supplied, expected)
    ):
        return True

    # Web mode: accept ?token=<value> as Bearer-equivalent
    if is_web_mode():
        url_token = request.query_params.get("token")
        if url_token and hmac.compare_digest(url_token, expected):
            return True

    return False


# Non-API paths that stay protected even in web mode. Everything else outside
# /api/ is the bundled SPA (dist-web): index.html, /sage.svg, /pet.html, fonts,
# SPA routes… — the browser has to be able to load those unauthenticated, and
# they contain no user data. /health/ready is excluded because its body lists
# per-module error details (command paths, disk space); the FastAPI docs pages
# would otherwise expose the full API surface.
_WEB_MODE_PROTECTED_PATHS = frozenset({"/health/ready", "/docs", "/redoc", "/openapi.json"})


def is_public_path(path: str) -> bool:
    """Return whether a path is needed by a supervisor before authentication."""
    if path in _PUBLIC_PATHS:
        return True
    # Web mode: the SPA bundle is public, the API is not.
    if is_web_mode():
        if path in _WEB_MODE_PROTECTED_PATHS or path.startswith("/api/"):
            return False
        return True
    return False


def require_local_auth(
    request: Request,
) -> None:
    """Require an exact Bearer capability without exposing token details."""
    if not is_local_auth_valid(request):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="本地授权凭据无效或缺失",
            headers={"WWW-Authenticate": "Bearer"},
        )


class LocalAuthMiddleware:
    """Enforce the process-local capability as a pure ASGI middleware.

    This is deliberately NOT a ``BaseHTTPMiddleware``.  Starlette implements
    that base class with an anyio task group plus a request/response memory
    object stream per call, so every request pays extra event-loop scheduling
    hops.  Under the concurrent-write load exercised by
    ``tests/integration/test_event_loop_blocking.py`` that overhead pushed the
    ``/health`` P99 from tens of milliseconds to several hundred, because the
    probe's own responses had to be pumped through the same event loop that was
    already saturated by 200 in-flight session writes.  A plain ASGI callable
    adds one ``await`` and no streams, keeping the loop free for the probes.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if (
            scope.get("method") != "OPTIONS"
            and not is_public_path(scope["path"])
            and not is_local_auth_valid(Request(scope, receive))
        ):
            response = JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"detail": "本地授权凭据无效或缺失"},
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


# Make direct route-module imports safe while lifespan is not running (for tests
# and ASGI embedding). Production lifespan re-reads the environment explicitly.
initialize_local_auth_token()
