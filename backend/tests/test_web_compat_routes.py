"""Tests for backend.api.web_compat_routes — browser compatibility diagnostics."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException, Request

from backend.api import web_compat_routes
from backend.api.web_compat_routes import (
    OpenBrowserBody,
    _is_loopback,
    get_web_compat,
    open_browser,
    router,
)
from backend.cli import web


<<<<<<< HEAD
def _make_request(host: str | None, port: int = 12345) -> Request:
=======
def _make_request(
    host: str | None, port: int = 12345, headers: list | None = None
) -> Request:
>>>>>>> origin/main
    """Build a synthetic Starlette Request with the given client host.

    Starlette 0.35's TestClient hardcodes client.host="testclient", so the
    endpoint is exercised directly against a hand-built ASGI scope.
    """
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "path": "/api/v1/web/compat",
        "raw_path": b"/api/v1/web/compat",
        "query_string": b"",
<<<<<<< HEAD
        "headers": [],
=======
        "headers": list(headers or []),
>>>>>>> origin/main
        "client": None if host is None else (host, port),
        "server": ("127.0.0.1", 8765),
        "scheme": "http",
    }
    return Request(scope)


def _fake_candidate(**overrides) -> web.BrowserCandidate:
    defaults = {
        "id": "chrome",
        "display_name": "Google Chrome",
        "executable": Path("/usr/bin/google-chrome"),
        "version": (120, 0, 6099, 109),
        "min_version": (109,),
        "compatible": True,
    }
    defaults.update(overrides)
    return web.BrowserCandidate(**defaults)


# ── routing ──────────────────────────────────────────────────────────────────


def test_router_exposes_compat_path() -> None:
    """Test that the compat endpoint is mounted under the router prefix.

    ``backend/main.py`` mounts this router with ``prefix="/api/v1"``, so the
    composed path is ``/api/v1/web/compat``.
    """
    paths = {route.path for route in router.routes}
    assert "/web/compat" in paths
    assert "/web/open-browser" in paths


def test_router_composes_to_api_v1_web_paths() -> None:
    """Test that mounting the router the way main.py does yields /api/v1/web/*."""
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    paths = {route.path for route in app.routes}
    assert "/api/v1/web/compat" in paths
    assert "/api/v1/web/open-browser" in paths


# ── _is_loopback ─────────────────────────────────────────────────────────────


def test_is_loopback_accepts_ipv4_loopback() -> None:
    assert _is_loopback(_make_request("127.0.0.1")) is True


def test_is_loopback_accepts_ipv6_loopback() -> None:
    assert _is_loopback(_make_request("::1")) is True


def test_is_loopback_rejects_private_lan_address() -> None:
    assert _is_loopback(_make_request("192.168.1.100")) is False


def test_is_loopback_rejects_public_address() -> None:
    assert _is_loopback(_make_request("203.0.113.7")) is False


def test_is_loopback_rejects_none_client() -> None:
    assert _is_loopback(_make_request(None)) is False


<<<<<<< HEAD
=======
def test_is_loopback_rejects_forwarded_non_loopback_client() -> None:
    request = _make_request("127.0.0.1", headers=[(b"x-forwarded-for", b"192.168.1.100")])
    assert _is_loopback(request) is False


def test_is_loopback_rejects_forwarded_chain() -> None:
    request = _make_request(
        "127.0.0.1", headers=[(b"x-forwarded-for", b"203.0.113.7, 127.0.0.1")]
    )
    assert _is_loopback(request) is False


def test_is_loopback_rejects_forwarded_real_ip() -> None:
    request = _make_request("127.0.0.1", headers=[(b"x-real-ip", b"10.0.0.8")])
    assert _is_loopback(request) is False


def test_is_loopback_accepts_loopback_forwarded_client() -> None:
    request = _make_request("127.0.0.1", headers=[(b"x-forwarded-for", b"127.0.0.1")])
    assert _is_loopback(request) is True


>>>>>>> origin/main
# ── get_web_compat ───────────────────────────────────────────────────────────


async def test_get_web_compat_returns_server_info(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that the endpoint returns build target and requirements."""
    monkeypatch.setattr(
        web_compat_routes, "detect_installed_browsers", lambda _env: []
    )

    result = get_web_compat(_make_request("127.0.0.1"))

    assert result["server"]["build_target"] == "es2020"
    assert "ES Modules" in result["server"]["requires"]
    assert "detected" in result


async def test_get_web_compat_serializes_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that detected browsers are serialized into the response."""
    monkeypatch.setattr(
        web_compat_routes,
        "detect_installed_browsers",
        lambda _env: [_fake_candidate()],
    )

    result = get_web_compat(_make_request("127.0.0.1"))

    detected = result["detected"]
    assert len(detected) == 1
    assert detected[0]["id"] == "chrome"
    assert detected[0]["name"] == "Google Chrome"
    assert detected[0]["version"] == "120.0.6099.109"
    assert detected[0]["compatible"] is True


async def test_get_web_compat_handles_unknown_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that a browser with undetectable version reports version=None."""
    monkeypatch.setattr(
        web_compat_routes,
        "detect_installed_browsers",
        lambda _env: [
            _fake_candidate(id="firefox", display_name="Mozilla Firefox", version=None, compatible=False)
        ],
    )

    result = get_web_compat(_make_request("127.0.0.1"))

    detected = result["detected"]
    assert detected[0]["version"] is None
    assert detected[0]["compatible"] is False


async def test_get_web_compat_rejects_non_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that a non-loopback request is refused with 403."""
    monkeypatch.setattr(
        web_compat_routes, "detect_installed_browsers", lambda _env: []
    )

    response = get_web_compat(_make_request("192.168.1.100"))

    assert response.status_code == 403
    assert "loopback" in response.body.decode("utf-8").lower()


# ── open_browser ─────────────────────────────────────────────────────────────


def _post_request(host: str | None) -> Request:
    """Build a synthetic Request for the POST endpoint."""
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "path": "/api/v1/web/open-browser",
        "raw_path": b"/api/v1/web/open-browser",
        "query_string": b"",
        "headers": [],
        "client": None if host is None else (host, 12345),
        "server": ("127.0.0.1", 8765),
        "scheme": "http",
    }
    return Request(scope)


@pytest.fixture()
def captured_launch(monkeypatch: pytest.MonkeyPatch) -> list:
    """Patch the launcher and record the calls it receives."""
    calls: list = []

    def fake_launch(candidate: web.BrowserCandidate, url: str) -> object:
        calls.append((candidate, url))
        return object()

    monkeypatch.setattr(web_compat_routes, "_launch_browser_app_mode", fake_launch)
    monkeypatch.setattr(
        web_compat_routes, "_save_browser_preference", lambda _env, _bid: True
    )
    return calls


async def test_open_browser_launches_detected_browser(
    monkeypatch: pytest.MonkeyPatch, captured_launch: list
) -> None:
    """Test that a detected browser id is launched with the local URL."""
    monkeypatch.setattr(
        web_compat_routes,
        "detect_installed_browsers",
        lambda _env: [_fake_candidate()],
    )
    monkeypatch.setenv("PYTHON_BACKEND_PORT", "8765")

    result = open_browser(
        OpenBrowserBody(browser_id="chrome"), _post_request("127.0.0.1")
    )

    assert result["ok"] is True
    assert result["browser_id"] == "chrome"
    assert result["name"] == "Google Chrome"
    assert len(captured_launch) == 1
    candidate, url = captured_launch[0]
    assert candidate.id == "chrome"
    assert url.startswith("http://127.0.0.1:8765/?token=")


async def test_open_browser_saves_preference(
    monkeypatch: pytest.MonkeyPatch, captured_launch: list
) -> None:
    """Test that the chosen browser is remembered for the next launch."""
    saved: list = []
    monkeypatch.setattr(
        web_compat_routes,
        "detect_installed_browsers",
        lambda _env: [_fake_candidate()],
    )
    monkeypatch.setattr(
        web_compat_routes,
        "_save_browser_preference",
        lambda _env, browser_id: saved.append(browser_id) or True,
    )

    open_browser(
        OpenBrowserBody(browser_id="chrome"), _post_request("127.0.0.1")
    )

    assert saved == ["chrome"]


async def test_open_browser_rejects_unknown_browser(
    monkeypatch: pytest.MonkeyPatch, captured_launch: list
) -> None:
    """Test that a browser id outside the detection result is refused."""
    monkeypatch.setattr(
        web_compat_routes,
        "detect_installed_browsers",
        lambda _env: [_fake_candidate()],
    )

    with pytest.raises(HTTPException) as exc_info:
        open_browser(
            OpenBrowserBody(browser_id="notepad"), _post_request("127.0.0.1")
        )

    assert exc_info.value.status_code == 404
    assert captured_launch == []


async def test_open_browser_rejects_arbitrary_path(
    monkeypatch: pytest.MonkeyPatch, captured_launch: list
) -> None:
    """Test that an executable path cannot be smuggled in as browser_id."""
    monkeypatch.setattr(
        web_compat_routes,
        "detect_installed_browsers",
        lambda _env: [_fake_candidate()],
    )

    with pytest.raises(HTTPException) as exc_info:
        open_browser(
            OpenBrowserBody(browser_id="/usr/bin/evil"),
            _post_request("127.0.0.1"),
        )

    assert exc_info.value.status_code == 404
    assert captured_launch == []


async def test_open_browser_rejects_incompatible_browser(
    monkeypatch: pytest.MonkeyPatch, captured_launch: list
) -> None:
    """Test that a browser below the version gate is refused with 409.

    Launching it would hand the user a second white page, so the endpoint
    refuses instead of opening it.
    """
    monkeypatch.setattr(
        web_compat_routes,
        "detect_installed_browsers",
        lambda _env: [
            _fake_candidate(version=(90, 0, 4430, 93), compatible=False)
        ],
    )

    with pytest.raises(HTTPException) as exc_info:
        open_browser(
            OpenBrowserBody(browser_id="chrome"), _post_request("127.0.0.1")
        )

    assert exc_info.value.status_code == 409
    assert "109" in exc_info.value.detail
    assert captured_launch == []


async def test_open_browser_rejects_non_loopback(
    monkeypatch: pytest.MonkeyPatch, captured_launch: list
) -> None:
    """Test that a non-loopback request is refused with 403."""
    monkeypatch.setattr(
        web_compat_routes,
        "detect_installed_browsers",
        lambda _env: [_fake_candidate()],
    )

    with pytest.raises(HTTPException) as exc_info:
        open_browser(
            OpenBrowserBody(browser_id="chrome"), _post_request("192.168.1.100")
        )

    assert exc_info.value.status_code == 403
    assert captured_launch == []


async def test_open_browser_rejects_blank_browser_id(
    monkeypatch: pytest.MonkeyPatch, captured_launch: list
) -> None:
    """Test that an empty browser id is refused with 400."""
    monkeypatch.setattr(
        web_compat_routes,
        "detect_installed_browsers",
        lambda _env: [_fake_candidate()],
    )

    with pytest.raises(HTTPException) as exc_info:
        open_browser(OpenBrowserBody(browser_id="   "), _post_request("127.0.0.1"))

    assert exc_info.value.status_code == 400
    assert captured_launch == []


async def test_open_browser_reports_launch_failure(
    monkeypatch: pytest.MonkeyPatch, captured_launch: list
) -> None:
    """Test that a failed spawn surfaces as HTTP 500 instead of a silent no-op."""
    monkeypatch.setattr(
        web_compat_routes,
        "detect_installed_browsers",
        lambda _env: [_fake_candidate()],
    )

    def boom(_candidate: web.BrowserCandidate, _url: str) -> object:
        raise OSError("exec format error")

    monkeypatch.setattr(web_compat_routes, "_launch_browser_app_mode", boom)

    with pytest.raises(HTTPException) as exc_info:
        open_browser(
            OpenBrowserBody(browser_id="chrome"), _post_request("127.0.0.1")
        )

    assert exc_info.value.status_code == 500
    # MEDIUM-7: error detail must NOT leak local filesystem paths
    assert "exec format error" not in exc_info.value.detail
    assert "请稍后重试" in exc_info.value.detail


async def test_open_browser_response_carries_no_token(
    monkeypatch: pytest.MonkeyPatch, captured_launch: list
) -> None:
    """Test that the capability token never appears in the response body."""
    monkeypatch.setattr(
        web_compat_routes,
        "detect_installed_browsers",
        lambda _env: [_fake_candidate()],
    )
    monkeypatch.setattr(
        web_compat_routes,
        "get_local_auth_token",
        lambda: "super-secret-capability",
    )

    result = open_browser(
        OpenBrowserBody(browser_id="chrome"), _post_request("127.0.0.1")
    )

    assert "super-secret-capability" not in repr(result)
    assert "token" not in result


# ── auth middleware integration ──────────────────────────────────────────────


def _auth_app() -> FastAPI:
    """Build an app carrying the real auth middleware and the compat router."""
    from backend.api.local_auth import LocalAuthMiddleware

    app = FastAPI()
    app.add_middleware(LocalAuthMiddleware)
    app.include_router(router, prefix="/api/v1")
    return app


def test_compat_endpoint_requires_local_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that LocalAuthMiddleware rejects an unauthenticated caller.

    The compat routes live under /api/, so the process-local capability is
    required on top of the loopback check.
    """
    from fastapi.testclient import TestClient

    monkeypatch.setattr(
        web_compat_routes, "detect_installed_browsers", lambda _env: []
    )
    # The loopback guard has its own unit tests; neutralize it here so this
    # test isolates the auth middleware.
    monkeypatch.setattr(web_compat_routes, "_is_loopback", lambda _req: True)

    client = TestClient(_auth_app())
    # An explicitly empty Authorization header clears the capability the
    # shared test fixture injects.
    response = client.get("/api/v1/web/compat", headers={"Authorization": ""})
    assert response.status_code == 401


def test_compat_endpoint_accepts_authenticated_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that a caller carrying the capability gets a 200."""
    from fastapi.testclient import TestClient

    from backend.api.local_auth import get_local_auth_token

    monkeypatch.setattr(
        web_compat_routes, "detect_installed_browsers", lambda _env: []
    )
    monkeypatch.setattr(web_compat_routes, "_is_loopback", lambda _req: True)

    client = TestClient(_auth_app())
    response = client.get(
        "/api/v1/web/compat",
        headers={"Authorization": f"Bearer {get_local_auth_token()}"},
    )
    assert response.status_code == 200
    assert response.json()["server"]["build_target"] == "es2020"
