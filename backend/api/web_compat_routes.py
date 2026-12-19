"""Web compatibility diagnostic endpoints.

Provides browser detection and compatibility information for the web fallback
mode. Used by the frontend fallback page to show available browsers and allow
one-click browser switching.

Security: All endpoints require loopback-only access (127.0.0.1 or ::1).
Both endpoints live under ``/api/`` so ``LocalAuthMiddleware`` additionally
requires the process-local capability; the loopback check below is defence in
depth on top of that.
"""
from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from backend.api.local_auth import get_local_auth_token
from backend.cli import web
from backend.cli.web import (
    BrowserCandidate,
    _launch_browser_app_mode,
    _save_browser_preference,
    build_web_url,
    detect_installed_browsers,
)

router = APIRouter(prefix="/web", tags=["web"])

#: Browser ids that may be requested by ``POST /api/v1/web/open-browser``.
#: The whitelist is the *detection result*, not a caller-supplied path — a
#: request may never name an executable the backend did not find itself.
_MAX_BROWSER_ID_LEN = 64


def _is_loopback(request: Request) -> bool:
<<<<<<< HEAD
    """Check if the request comes from localhost."""
    client = request.client
    if client is None:
        return False
    return client.host in {"127.0.0.1", "::1"}
=======
    """Check if the request comes from localhost.

    同机反向代理（nginx/caddy）会把真实客户端地址写入 ``X-Forwarded-For`` /
    ``X-Real-IP``，此时 ``request.client.host`` 恒为 127.0.0.1；这些头一旦
    携带非回环地址即视为非本机请求，防止反代后的远程访问借回环假象调用
    ``/api/v1/web/*``。
    """
    client = request.client
    if client is None:
        return False
    if client.host not in {"127.0.0.1", "::1"}:
        return False
    for header in ("x-forwarded-for", "x-real-ip"):
        raw = request.headers.get(header)
        if raw:
            first = raw.split(",")[0].strip()
            if first not in {"127.0.0.1", "::1"}:
                return False
    return True
>>>>>>> origin/main


def _serialize_candidate(candidate: BrowserCandidate) -> dict:
    """Serialize a BrowserCandidate to a JSON-compatible dict."""
    version_str = (
        ".".join(str(v) for v in candidate.version) if candidate.version else None
    )
    return {
        "id": candidate.id,
        "name": candidate.display_name,
        "version": version_str,
        "compatible": candidate.compatible,
    }


def _local_web_port() -> int:
    """Return the port this backend actually listens on."""
    raw = os.environ.get("PYTHON_BACKEND_PORT")
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return web.DEFAULT_PORT


def _local_web_url() -> str:
    """Build the Sage web URL from this process's own port and capability.

    The URL is always assembled server-side: the caller never supplies a
    target, so the endpoint can only ever open Sage's own origin.
    """
    return build_web_url(_local_web_port(), get_local_auth_token())


class OpenBrowserBody(BaseModel):
    """Body of ``POST /api/v1/web/open-browser``."""

    browser_id: str = Field(..., max_length=_MAX_BROWSER_ID_LEN)


@router.get("/compat")
def get_web_compat(request: Request) -> dict:
    """Return browser compatibility information.

    Response format:
    {
      "server": {
        "build_target": "es2020",
        "requires": ["ES Modules", "fetch", "AbortController", "ResizeObserver"]
      },
      "detected": [
        {"id": "chrome", "name": "Google Chrome", "version": "120.0.6099.109", "compatible": true}
      ]
    }

    Security: Loopback-only (127.0.0.1 or ::1).

    Note: this is a sync handler so FastAPI runs it in a threadpool — the
    browser detection spawns a subprocess per candidate (up to 9 s total)
    which would block the event loop otherwise.
    """
    if not _is_loopback(request):
        from fastapi.responses import JSONResponse

        return JSONResponse(
            status_code=403,
            content={"detail": "Web compat endpoint is loopback-only"},
        )

    browsers = detect_installed_browsers(os.environ)
    detected = [_serialize_candidate(b) for b in browsers]

    return {
        "server": {
            "build_target": "es2020",
            "requires": ["ES Modules", "fetch", "AbortController", "ResizeObserver"],
        },
        "detected": detected,
    }


@router.post("/open-browser")
def open_browser(body: OpenBrowserBody, request: Request) -> dict:
    """Launch a detected browser with Sage's own web URL (app mode).

    Body: ``{"browser_id": "chrome"}``.

    Security constraints:
      - **loopback only** — the request must originate from 127.0.0.1 / ::1.
      - **detection whitelist** — ``browser_id`` must match one of the
        browsers *this backend found on the machine*. Arbitrary executable
        paths are never accepted, so the endpoint cannot be used to launch
        an arbitrary process.
      - **version gate** — a detected browser that is below the compatibility
        threshold is refused with 409; launching it would only produce
        another white page.
      - **same-origin URL** — the target URL is assembled server-side from
        the backend's own port and capability; the caller cannot influence
        where the browser is sent.

    The capability token is deliberately absent from the response body —
    ``LocalAuthMiddleware`` documents that it is never returned by an API.

    Note: sync handler so browser detection (subprocess per candidate) runs
    in the threadpool rather than blocking the event loop.
    """
    if not _is_loopback(request):
        raise HTTPException(
            status_code=403, detail="Web compat endpoint is loopback-only"
        )

    browser_id = (body.browser_id or "").strip()
    if not browser_id:
        raise HTTPException(status_code=400, detail="browser_id 不能为空")

    browsers = detect_installed_browsers(os.environ)
    candidate = next((b for b in browsers if b.id == browser_id), None)
    if candidate is None:
        raise HTTPException(
            status_code=404, detail=f"未检测到浏览器 '{browser_id}'"
        )
    if not candidate.compatible:
        # Launching a browser that cannot run the SPA bundle would hand the
        # user a second white page. Refuse with an actionable message instead.
        min_version = ".".join(str(v) for v in candidate.min_version)
        raise HTTPException(
            status_code=409,
            detail=(
                f"{candidate.display_name} 版本过低，无法运行 Sage"
                f"（需要 {min_version}+）"
            ),
        )

    url = _local_web_url()
    try:
        _launch_browser_app_mode(candidate, url)
    except OSError:
        # Intentionally omit ``exc`` — it may contain local filesystem paths
        # (e.g. the executable path), which should not leak to the client.
        raise HTTPException(
            status_code=500,
            detail=f"启动 {candidate.display_name} 失败，请稍后重试",
        )

    # Remember the choice so the next launch opens the same browser.
    _save_browser_preference(os.environ, candidate.id)

    return {
        "ok": True,
        "browser_id": candidate.id,
        "name": candidate.display_name,
        "compatible": candidate.compatible,
    }
