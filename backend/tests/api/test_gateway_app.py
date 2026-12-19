"""认证网关 API 集成测试：登录/会话/账号管理/实例反向代理。"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.auth_gateway import supervisor as supervisor_module
from backend.auth_gateway.app import SESSION_COOKIE, create_app
from backend.auth_gateway.auth import hash_password, issue_session, session_id_for_token
from backend.auth_gateway.store import GatewayStore
from backend.auth_gateway.supervisor import (
    GatewaySettings,
    InstanceHandle,
    InstanceStartError,
    InstanceSupervisor,
)


class _FakeProc:
    def __init__(self, pid: int = 4321) -> None:
        self.pid = pid
        self.exit_code = None
        self.terminated = False

    def poll(self):
        return self.exit_code

    def terminate(self) -> None:
        self.terminated = True
        self.exit_code = -15

    def kill(self) -> None:
        self.exit_code = -9

    def wait(self, timeout=None):
        return self.exit_code


class _UpstreamHandler(BaseHTTPRequestHandler):
    """假的后端实例：/health + 回显请求 + NDJSON 流。"""

    protocol_version = "HTTP/1.1"
    records: list = []

    def log_message(self, *_args):
        return

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            chunks = []
            while True:
                line = self.rfile.readline().strip()
                if not line:
                    continue
                size = int(line.split(b";", 1)[0], 16)
                if size == 0:
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                        pass
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.read(2)  # 尾部 CRLF
            return b"".join(chunks)
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _handle(self) -> None:
        body = self._read_body()
        parsed = urllib.parse.urlsplit(self.path)
        type(self).records.append(
            {
                "method": self.command,
                "path": parsed.path,
                "query": parsed.query,
                "local_auth": self.headers.get("X-Sage-Local-Authorization"),
                "cookie": self.headers.get("Cookie"),
                "body": body.decode("utf-8", "replace"),
            }
        )
        if parsed.path == "/health":
            self._send_json(200, {"status": "ok"})
            return
        if parsed.path == "/api/v1/set-cookie":
            body2 = b'{"set": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Set-Cookie", "sage_gateway_session=evil; Path=/")
            self.send_header("Content-Length", str(len(body2)))
            self.end_headers()
            self.wfile.write(body2)
            return
        if parsed.path == "/api/v1/stream":
            chunks = [b'{"n": 1}\n', b'{"n": 2}\n']
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Content-Length", str(sum(len(c) for c in chunks)))
            self.end_headers()
            for chunk in chunks:
                self.wfile.write(chunk)
                self.wfile.flush()
            return
        self._send_json(
            200,
            {
                "echo": True,
                "method": self.command,
                "path": parsed.path,
                "query": parsed.query,
                "local_auth": self.headers.get("X-Sage-Local-Authorization"),
                "saw_cookie": self.headers.get("Cookie"),
                "body": body.decode("utf-8", "replace"),
            },
        )

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle  # noqa: N815


@pytest.fixture()
def gw(tmp_path: Path, monkeypatch):
    _UpstreamHandler.records = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _UpstreamHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    upstream_port = server.server_address[1]

    settings = GatewaySettings(
        data_root=tmp_path / "gw",
        db_path=tmp_path / "gw" / "gateway.db",
        audit_path=tmp_path / "gw" / "audit.jsonl",
        backend_cwd=tmp_path,
        python_executable="python-test",
        port_start=upstream_port,
        health_timeout=5.0,
        session_ttl_seconds=3600,
        cookie_secure=False,
        monitor_interval=0.0,
    )
    store = GatewayStore(settings.db_path)
    spawned: list = []

    def fake_spawn(argv, cwd, env):
        spawned.append({"argv": argv, "env": dict(env)})
        return _FakeProc()

    # 测试里实例端口指向已绑定端口的假上游，跳过真实端口空闲探测
    monkeypatch.setattr(supervisor_module, "_port_free", lambda _port: True)
    supervisor = InstanceSupervisor(
        store,
        settings,
        spawn=fake_spawn,
        health_probe=lambda *_args: True,
    )
    app = create_app(store=store, supervisor=supervisor, settings=settings)

    admin = store.create_account("admin", hash_password("admin-pass-1"), role="admin")
    alice = store.create_account("alice", hash_password("alice-pass-1"))
    bob = store.create_account("bob", hash_password("bob-pass-1"))
    store.upsert_instance(
        alice["id"],
        port=upstream_port,
        data_dir=str(tmp_path / "users" / alice["id"]),
        db_path=str(tmp_path / "users" / alice["id"] / "sage.db"),
        state="stopped",
    )
    result = {
        "app": app,
        "store": store,
        "supervisor": supervisor,
        "settings": settings,
        "records": lambda: _UpstreamHandler.records,
        "spawned": spawned,
        "upstream_port": upstream_port,
        "admin": admin,
        "alice": alice,
        "bob": bob,
    }
    try:
        yield result
    finally:
        server.shutdown()
        server.server_close()


def _login(client: TestClient, username: str, password: str):
    return client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )


def test_unauthenticated_requests_rejected(gw) -> None:
    with TestClient(gw["app"]) as client:
        assert client.get("/api/v1/auth/me").status_code == 401
        assert client.get("/api/v1/sessions").status_code == 401


def test_login_sets_cookie_and_me_works(gw) -> None:
    with TestClient(gw["app"]) as client:
        resp = _login(client, "alice", "alice-pass-1")
        assert resp.status_code == 200
        assert resp.json()["account"]["username"] == "alice"
        set_cookie = resp.headers.get("set-cookie", "")
        assert SESSION_COOKIE + "=" in set_cookie
        assert "HttpOnly" in set_cookie
        lowered = set_cookie.lower()
        assert "secure" not in lowered  # 测试配置 cookie_secure=False
        assert "samesite=lax" in lowered
        assert "path=/" in lowered
        assert "max-age=3600" in lowered
        me = client.get("/api/v1/auth/me")
        assert me.status_code == 200
        assert me.json()["account"]["username"] == "alice"


def test_login_wrong_password_and_unknown_user(gw) -> None:
    with TestClient(gw["app"]) as client:
        assert _login(client, "alice", "nope-nope").status_code == 401
        assert _login(client, "ghost", "whatever1").status_code == 401
    lines = [
        json.loads(line)
        for line in gw["settings"].audit_path.read_text(encoding="utf-8").splitlines()
    ]
    assert sum(1 for e in lines if e["event"] == "login.failed") == 2


def test_login_rejects_foreign_origin(gw) -> None:
    with TestClient(gw["app"]) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"username": "alice", "password": "alice-pass-1"},
            headers={"Origin": "https://evil.example"},
        )
        assert resp.status_code == 403


def test_proxy_injects_instance_token_and_strips_cookie(gw) -> None:
    with TestClient(gw["app"]) as client:
        _login(client, "alice", "alice-pass-1")
        resp = client.get(
            "/api/v1/echo?x=1",
            headers={"X-Sage-Local-Authorization": "Bearer forged-token"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["echo"] is True
        assert data["path"] == "/api/v1/echo"
        assert data["query"] == "x=1"
        assert data["saw_cookie"] is None  # 网关会话 cookie 不转发给实例
        handle = gw["supervisor"].handle_for(gw["alice"]["id"])
        assert handle is not None
        assert data["local_auth"] == f"Bearer {handle.token}"


def test_proxy_forwards_method_and_body(gw) -> None:
    with TestClient(gw["app"]) as client:
        _login(client, "alice", "alice-pass-1")
        resp = client.post("/api/v1/echo", json={"a": 1})
        assert resp.status_code == 200
        data = resp.json()
        assert data["method"] == "POST"
        assert json.loads(data["body"]) == {"a": 1}
        records = gw["records"]()
        assert records[-1]["method"] == "POST"


def test_proxy_streams_ndjson(gw) -> None:
    with TestClient(gw["app"]) as client:
        _login(client, "alice", "alice-pass-1")
        resp = client.get("/api/v1/stream")
        assert resp.status_code == 200
        lines = [json.loads(line) for line in resp.text.strip().splitlines()]
        assert lines == [{"n": 1}, {"n": 2}]


def test_logout_invalidates_session(gw) -> None:
    with TestClient(gw["app"]) as client:
        _login(client, "alice", "alice-pass-1")
        token = client.cookies.get(SESSION_COOKIE)
        assert token
        assert client.post("/api/v1/auth/logout").status_code == 200
        assert client.get("/api/v1/auth/me").status_code == 401
        # 旧 cookie 复用同样失效
        resp = client.get(
            "/api/v1/auth/me", headers={"Cookie": f"{SESSION_COOKIE}={token}"}
        )
        assert resp.status_code == 401


def test_expired_session_rejected(gw) -> None:
    token, _ = issue_session(
        gw["store"], gw["alice"]["id"], ttl=-10, now=time.time() - 100
    )
    with TestClient(gw["app"]) as client:
        resp = client.get(
            "/api/v1/auth/me", headers={"Cookie": f"{SESSION_COOKIE}={token}"}
        )
        assert resp.status_code == 401


def test_disabled_user_login_and_session_rejected(gw) -> None:
    with TestClient(gw["app"]) as client:
        _login(client, "alice", "alice-pass-1")
        token = client.cookies.get(SESSION_COOKIE)
        gw["store"].update_account(gw["alice"]["id"], disabled=True)
        resp = client.get(
            "/api/v1/auth/me", headers={"Cookie": f"{SESSION_COOKIE}={token}"}
        )
        assert resp.status_code == 401
        assert _login(client, "alice", "alice-pass-1").status_code == 401


def test_admin_account_crud_and_permissions(gw) -> None:
    with TestClient(gw["app"]) as client:
        _login(client, "alice", "alice-pass-1")
        assert client.get("/api/v1/admin/accounts").status_code == 403
        client.post("/api/v1/auth/logout")

        _login(client, "admin", "admin-pass-1")
        listed = client.get("/api/v1/admin/accounts")
        assert listed.status_code == 200
        assert len(listed.json()["accounts"]) == 3

        created = client.post(
            "/api/v1/admin/accounts",
            json={"username": "charlie", "password": "charlie-pass-1"},
        )
        assert created.status_code == 201
        account_id = created.json()["account"]["id"]
        assert (
            client.post(
                "/api/v1/admin/accounts",
                json={"username": "charlie", "password": "charlie-pass-1"},
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/api/v1/admin/accounts",
                json={"username": "dave", "password": "short"},
            ).status_code
            == 400
        )

        patched = client.patch(
            f"/api/v1/admin/accounts/{account_id}",
            json={"display_name": "Charlie"},
        )
        assert patched.status_code == 200
        assert patched.json()["account"]["display_name"] == "Charlie"

        reset = client.post(
            f"/api/v1/admin/accounts/{account_id}/password",
            json={"password": "new-charlie-pass"},
        )
        assert reset.status_code == 200

        assert (
            client.patch(
                f"/api/v1/admin/accounts/{gw['admin']['id']}",
                json={"disabled": True},
            ).status_code
            == 400
        )

    lines = [
        json.loads(line)
        for line in gw["settings"].audit_path.read_text(encoding="utf-8").splitlines()
    ]
    events = {entry["event"] for entry in lines}
    assert {"account.created", "account.updated", "account.password_reset"} <= events


def test_admin_disable_stops_instance_and_invalidates_sessions(gw) -> None:
    with TestClient(gw["app"]) as alice_client:
        _login(alice_client, "alice", "alice-pass-1")
        assert alice_client.get("/api/v1/echo").status_code == 200
        assert gw["supervisor"].handle_for(gw["alice"]["id"]) is not None
        with TestClient(gw["app"]) as admin_client:
            _login(admin_client, "admin", "admin-pass-1")
            resp = admin_client.patch(
                f"/api/v1/admin/accounts/{gw['alice']['id']}",
                json={"disabled": True},
            )
            assert resp.status_code == 200
        # 禁用前已持有的活跃会话立即失效（无需先 logout）
        assert alice_client.get("/api/v1/auth/me").status_code == 401
        assert alice_client.get("/api/v1/echo").status_code == 401
    assert gw["supervisor"].handle_for(gw["alice"]["id"]) is None
    assert gw["store"].get_instance(gw["alice"]["id"])["state"] == "stopped"


def test_proxy_returns_503_when_instance_unavailable(gw, monkeypatch) -> None:
    def _boom(_account_id):
        raise InstanceStartError("实例退避中")

    monkeypatch.setattr(gw["supervisor"], "ensure_running", _boom)
    with TestClient(gw["app"]) as client:
        _login(client, "alice", "alice-pass-1")
        resp = client.get("/api/v1/echo")
        assert resp.status_code == 503
        assert "暂不可用" in resp.json()["detail"]


def test_proxy_returns_502_when_upstream_unreachable(gw, monkeypatch) -> None:
    dead = InstanceHandle(
        account_id=gw["alice"]["id"],
        port=1,
        token="t",
        pid=1,
        base_url="http://127.0.0.1:1",
        data_dir="",
        db_path="",
    )
    monkeypatch.setattr(gw["supervisor"], "ensure_running", lambda _aid: dead)
    with TestClient(gw["app"]) as client:
        _login(client, "alice", "alice-pass-1")
        resp = client.get("/api/v1/echo")
        assert resp.status_code == 502


def test_session_token_stored_hashed(gw) -> None:
    token, _ = issue_session(gw["store"], gw["alice"]["id"], ttl=600)
    assert gw["store"].get_session(session_id_for_token(token)) is not None
    assert gw["store"].get_session(token) is None


def test_cookie_secure_attribute_enabled_by_default_config(gw) -> None:
    import dataclasses

    secure_settings = dataclasses.replace(gw["settings"], cookie_secure=True)
    app = create_app(
        store=gw["store"], supervisor=gw["supervisor"], settings=secure_settings
    )
    with TestClient(app) as client:
        resp = _login(client, "alice", "alice-pass-1")
        assert resp.status_code == 200
        assert "secure" in resp.headers.get("set-cookie", "").lower()


def test_login_rejects_null_origin(gw) -> None:
    with TestClient(gw["app"]) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"username": "alice", "password": "alice-pass-1"},
            headers={"Origin": "null"},
        )
        assert resp.status_code == 403


def test_proxy_blocks_foreign_origin_on_unsafe_methods(gw) -> None:
    with TestClient(gw["app"]) as client:
        _login(client, "alice", "alice-pass-1")
        blocked = client.post(
            "/api/v1/echo",
            json={"a": 1},
            headers={"Origin": "https://evil.example"},
        )
        assert blocked.status_code == 403
        allowed = client.get(
            "/api/v1/echo", headers={"Origin": "https://evil.example"}
        )
        assert allowed.status_code == 200


def test_login_rate_limited_after_repeated_failures(gw) -> None:
    with TestClient(gw["app"]) as client:
        for _ in range(5):
            assert _login(client, "alice", "wrong-pass-1").status_code == 401
        throttled = _login(client, "alice", "alice-pass-1")
        assert throttled.status_code == 429
        # 其它用户名不受影响
        assert _login(client, "bob", "bob-pass-1").status_code == 200
    lines = [
        json.loads(line)
        for line in gw["settings"].audit_path.read_text(encoding="utf-8").splitlines()
    ]
    assert any(entry["event"] == "login.throttled" for entry in lines)


def test_proxy_strips_upstream_set_cookie(gw) -> None:
    with TestClient(gw["app"]) as client:
        _login(client, "alice", "alice-pass-1")
        resp = client.get("/api/v1/set-cookie")
        assert resp.status_code == 200
        assert "set-cookie" not in {key.lower() for key in resp.headers}


def test_admin_restart_instance_resets_failed_state(gw) -> None:
    gw["store"].update_instance(gw["alice"]["id"], state="failed", pid=None)
    with TestClient(gw["app"]) as client:
        _login(client, "admin", "admin-pass-1")
        resp = client.post(
            f"/api/v1/admin/accounts/{gw['alice']['id']}/restart-instance"
        )
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        # lifespan 退出时 shutdown() 会停掉实例，因此在上下文内断言 running
        assert gw["store"].get_instance(gw["alice"]["id"])["state"] == "running"


def test_restart_instance_rejected_for_disabled_account(gw) -> None:
    gw["store"].update_account(gw["bob"]["id"], disabled=True)
    with TestClient(gw["app"]) as client:
        _login(client, "admin", "admin-pass-1")
        resp = client.post(
            f"/api/v1/admin/accounts/{gw['bob']['id']}/restart-instance"
        )
        assert resp.status_code == 400


def test_login_rate_limit_resists_username_rotation(gw) -> None:
    with TestClient(gw["app"]) as client:
        for index in range(20):
            assert _login(client, f"ghost-{index}", "wrong-pass-1").status_code == 401
        # 同 IP 跨用户名累计失败 → IP 级锁定，新用户名与正确口令都 429
        assert _login(client, "ghost-new", "wrong-pass-1").status_code == 429
        assert _login(client, "alice", "alice-pass-1").status_code == 429
