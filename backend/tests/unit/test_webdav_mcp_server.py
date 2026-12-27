"""WebDAV MCP 服务器原型测试（scripts/webdav-mcp-server/server.py）。"""
from __future__ import annotations

import base64
import importlib.util
import json
import os
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SERVER_PATH = _REPO_ROOT / "scripts" / "webdav-mcp-server" / "server.py"


def _load_server_module():
    spec = importlib.util.spec_from_file_location(
        "sage_webdav_mcp_server", _SERVER_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wds = _load_server_module()

NOTES = "hello 世界\n"
HELLO = "plain hello"
_BASIC = "Basic " + base64.b64encode(b"user:pw").decode()
_BEARER = "Bearer test-token"
#: 跨 origin 重定向测试的目标 URL（由测试用例 monkeypatch.setitem 注入）
_REDIRECT_TARGET = {"url": "http://127.0.0.1:1/unset"}


class _FakeDavHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        return

    def _authorized(self) -> bool:
        if self.headers.get("Authorization") in (_BASIC, _BEARER):
            return True
        body = b"unauthorized"
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="dav"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return False

    def _tree(self, path: str):
        notes_size = len(NOTES.encode("utf-8"))
        if path == "/dav/":
            return [
                ("/dav/", True, None, None, "dav"),
                ("/dav/docs/", True, None, None, "docs"),
                (
                    "/dav/hello.txt",
                    False,
                    len(HELLO.encode("utf-8")),
                    '"h1"',
                    "hello.txt",
                ),
            ]
        if path == "/dav/docs/":
            return [
                ("/dav/docs/", True, None, None, "docs"),
                ("/dav/docs/notes.md", False, notes_size, '"n1"', "notes.md"),
            ]
        if path == "/dav/hello.txt":
            return [
                (
                    "/dav/hello.txt",
                    False,
                    len(HELLO.encode("utf-8")),
                    '"h1"',
                    "hello.txt",
                )
            ]
        if path == "/dav/docs/notes.md":
            return [("/dav/docs/notes.md", False, notes_size, '"n1"', "notes.md")]
        return None

    def do_PROPFIND(self):  # noqa: N802 — http.server 方法命名
        if not self._authorized():
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        path = urllib.parse.unquote(self.path)
        if path == "/dav/loop":
            self.send_response(302)
            self.send_header("Location", "/dav/loop")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/dav/evil-redirect":
            self.send_response(302)
            self.send_header("Location", "http://evil.example/dav/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/dav/docs":
            # 模拟真实 WebDAV 服务器对无尾斜杠目录的 301 重定向
            self.send_response(301)
            self.send_header("Location", "/dav/docs/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        entries = self._tree(path)
        depth = self.headers.get("Depth", "1")
        if entries is not None and depth == "0":
            entries = [e for e in entries if e[0] == path]
        if entries is None:
            body = b"not found"
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        parts = [
            '<?xml version="1.0" encoding="utf-8"?>',
            '<d:multistatus xmlns:d="DAV:">',
        ]
        for href, is_dir, size, etag, name in entries:
            if is_dir:
                rt = "<d:resourcetype><d:collection/></d:resourcetype>"
            else:
                rt = "<d:resourcetype/>"
            prop = f"<d:displayname>{name}</d:displayname>{rt}"
            if size is not None:
                prop += f"<d:getcontentlength>{size}</d:getcontentlength>"
            if etag:
                prop += f"<d:getetag>{etag}</d:getetag>"
            prop += (
                "<d:getlastmodified>Mon, 01 Dec 2026 00:00:00 GMT"
                "</d:getlastmodified>"
            )
            parts.append(
                f"<d:response><d:href>{href}</d:href><d:propstat>"
                f"<d:prop>{prop}</d:prop>"
                "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
            )
        parts.append("</d:multistatus>")
        body = "".join(parts).encode("utf-8")
        self.send_response(207)
        self.send_header("Content-Type", "application/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if not self._authorized():
            return
        path = urllib.parse.unquote(self.path)
        if path == "/dav/hop":
            self.send_response(302)
            self.send_header("Location", _REDIRECT_TARGET["url"])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        content = {"/dav/hello.txt": HELLO, "/dav/docs/notes.md": NOTES}.get(path)
        if content is None:
            body = b"not found"
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        data = content.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture()
def dav_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeDavHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def _base_url(server) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}/dav/"


# ── 纯函数单元测试 ────────────────────────────────────────────────────────────


def test_resolve_url_encodes_and_joins() -> None:
    config = wds.WebDavConfig.from_env({"WEBDAV_BASE_URL": "https://nas.internal/dav"})
    assert wds.resolve_url(config, "/") == "https://nas.internal/dav/"
    assert (
        wds.resolve_url(config, "docs/notes 1.md")
        == "https://nas.internal/dav/docs/notes%201.md"
    )
    assert wds.resolve_url(config, "a/b?x=1#frag") == "https://nas.internal/dav/a/b"


@pytest.mark.parametrize("bad", ["../etc/passwd", "docs/../secret", "a\\b", "a\x00b"])
def test_resolve_url_rejects_unsafe_paths(bad: str) -> None:
    config = wds.WebDavConfig.from_env({"WEBDAV_BASE_URL": "https://nas.internal/dav/"})
    with pytest.raises(wds.WebDavError):
        wds.resolve_url(config, bad)


def test_check_host_enforces_allowlist() -> None:
    config = wds.WebDavConfig.from_env({"WEBDAV_BASE_URL": "https://nas.internal/dav/"})
    with pytest.raises(wds.WebDavError):
        wds._check_host(config, "https://evil.example/dav/")
    wds._check_host(config, "https://nas.internal/dav/x")  # 不抛异常


def test_parse_multistatus_extracts_entries() -> None:
    xml = (
        b'<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">'
        b"<d:response><d:href>/dav/</d:href><d:propstat><d:prop>"
        b"<d:displayname>dav</d:displayname>"
        b"<d:resourcetype><d:collection/></d:resourcetype>"
        b"<d:getlastmodified>Mon, 01 Dec 2026 00:00:00 GMT</d:getlastmodified>"
        b"</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
        b"<d:response><d:href>/dav/a%20b.txt</d:href><d:propstat><d:prop>"
        b"<d:resourcetype/><d:getcontentlength>12</d:getcontentlength>"
        b'<d:getetag>"e1"</d:getetag>'
        b"</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
        b"</d:multistatus>"
    )
    entries = wds.parse_multistatus(xml, "https://nas.internal/dav/")
    assert entries[0]["path"] == ""
    assert entries[0]["is_dir"] is True
    assert entries[1]["path"] == "a b.txt"
    assert entries[1]["name"] == "a b.txt"  # displayname 缺失时分段名兜底
    assert entries[1]["size"] == 12
    assert entries[1]["etag"] == '"e1"'


# ── 经真实 McpClient 的端到端测试 ─────────────────────────────────────────────


def _client(server):
    from backend.mcp.client import McpClient
    from backend.mcp.config import ServerConfig

    cfg = ServerConfig(
        name="webdav_test",
        command=sys.executable,
        args=(str(_SERVER_PATH),),
        env={
            "WEBDAV_BASE_URL": _base_url(server),
            "WEBDAV_USERNAME": "user",
            "WEBDAV_PASSWORD": "pw",
        },
        timeout_seconds=15,
    )
    client = McpClient(cfg)
    client.start()
    return client


def _tool_payload(response: dict) -> dict:
    return json.loads(response["content"][0]["text"])


def test_mcp_client_end_to_end_list_stat_read(dav_server) -> None:
    client = _client(dav_server)
    try:
        tools = {t["name"] for t in client.list_tools()}
        assert tools == {"webdav_list", "webdav_stat", "webdav_read"}

        listed = _tool_payload(client.call_tool("webdav_list", {"path": "/"}))
        names = [e["name"] for e in listed["entries"]]
        assert names == ["docs", "hello.txt"]  # 目录在前；不含自身
        assert listed["entries"][0]["is_dir"] is True
        assert listed["entries"][1]["size"] == len(HELLO.encode("utf-8"))

        subtree = _tool_payload(client.call_tool("webdav_list", {"path": "docs"}))
        assert [e["path"] for e in subtree["entries"]] == ["docs/notes.md"]

        stat = _tool_payload(client.call_tool("webdav_stat", {"path": "hello.txt"}))
        assert stat["path"] == "hello.txt"
        assert stat["etag"] == '"h1"'

        read = _tool_payload(client.call_tool("webdav_read", {"path": "docs/notes.md"}))
        assert read["text"] == NOTES
        assert read["truncated"] is False
    finally:
        client.stop()


def test_mcp_client_tool_errors_are_is_error(dav_server) -> None:
    client = _client(dav_server)
    try:
        res = client.call_tool("webdav_read", {"path": "../secret.txt"})
        assert res.get("isError") is True
        assert ".." in res["content"][0]["text"]

        res = client.call_tool("webdav_list", {"path": "missing-dir"})
        assert res.get("isError") is True
        assert "404" in res["content"][0]["text"]
    finally:
        client.stop()


def test_mcp_client_respects_read_limit(dav_server) -> None:
    client = _client(dav_server)
    try:
        data = _tool_payload(
            client.call_tool("webdav_read", {"path": "docs/notes.md", "max_bytes": 4})
        )
        assert data["truncated"] is True
        assert data["text"] == NOTES[:4]
    finally:
        client.stop()


def test_server_exits_1_without_base_url() -> None:
    import subprocess

    env = {k: v for k, v in os.environ.items() if not k.startswith("WEBDAV_")}
    proc = subprocess.run(
        [sys.executable, str(_SERVER_PATH)],
        input="",
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 1
    assert "WEBDAV_BASE_URL" in proc.stderr


def _basic_config(server):
    return wds.WebDavConfig.from_env(
        {
            "WEBDAV_BASE_URL": _base_url(server),
            "WEBDAV_USERNAME": "user",
            "WEBDAV_PASSWORD": "pw",
        }
    )


def test_directory_301_redirect_is_followed(dav_server) -> None:
    data = wds.tool_list(_basic_config(dav_server), {"path": "docs"})
    assert [e["path"] for e in data["entries"]] == ["docs/notes.md"]


def test_redirect_to_disallowed_host_is_rejected(dav_server) -> None:
    with pytest.raises(wds.WebDavError, match="白名单"):
        wds.tool_list(_basic_config(dav_server), {"path": "evil-redirect"})


def test_redirect_rules_block_downgrade_and_foreign_scheme() -> None:
    config = wds.WebDavConfig.from_env(
        {"WEBDAV_BASE_URL": "https://nas.internal/dav/"}
    )
    with pytest.raises(wds.WebDavError, match="降级"):
        wds._resolve_redirect(
            config, "https://nas.internal/dav/a", "http://nas.internal/dav/a"
        )
    with pytest.raises(wds.WebDavError, match="协议"):
        wds._resolve_redirect(
            config, "https://nas.internal/dav/a", "ftp://nas.internal/dav/a"
        )


def test_same_origin_detects_host_and_scheme_change() -> None:
    assert wds._same_origin("https://nas/dav/a", "https://nas/dav/b") is True
    assert wds._same_origin("https://nas/a", "https://other/a") is False
    assert wds._same_origin("https://nas/a", "http://nas/a") is False


def test_bearer_token_config_and_request(dav_server) -> None:
    config = wds.WebDavConfig.from_env(
        {
            "WEBDAV_BASE_URL": _base_url(dav_server),
            "WEBDAV_BEARER_TOKEN": "test-token",
        }
    )
    assert config.headers["Authorization"] == "Bearer test-token"
    data = wds.tool_list(config, {"path": "/"})
    assert [e["name"] for e in data["entries"]] == ["docs", "hello.txt"]


def test_env_flag_blank_value_keeps_default() -> None:
    assert wds._env_flag({"X": ""}, "X", True) is True
    assert wds._env_flag({"X": "  "}, "X", True) is True
    assert wds._env_flag({"X": "0"}, "X", True) is False


@pytest.mark.parametrize(("raw", "expected"), [("", True), ("0", False), ("1", True)])
def test_verify_tls_env_parsing(raw: str, expected: bool) -> None:
    env = {"WEBDAV_BASE_URL": "https://nas.internal/dav/", "WEBDAV_VERIFY_TLS": raw}
    assert wds.WebDavConfig.from_env(env).verify_tls is expected


def test_allowed_hosts_normalizes_port_and_requires_base_host() -> None:
    config = wds.WebDavConfig.from_env(
        {
            "WEBDAV_BASE_URL": "https://nas.internal:5006/dav/",
            "WEBDAV_ALLOWED_HOSTS": "nas.internal:5006, OTHER.internal:443",
        }
    )
    assert config.allowed_hosts == ("nas.internal", "other.internal")
    wds._check_host(config, "https://other.internal/x")  # 不抛异常
    with pytest.raises(wds.WebDavError, match="未包含"):
        wds.WebDavConfig.from_env(
            {
                "WEBDAV_BASE_URL": "https://nas.internal/dav/",
                "WEBDAV_ALLOWED_HOSTS": "other.internal",
            }
        )


def test_malformed_multistatus_raises() -> None:
    with pytest.raises(wds.WebDavError, match="XML"):
        wds.parse_multistatus(b"<not-xml", "https://nas.internal/dav/")


def test_multistatus_rejects_doctype_entities() -> None:
    evil = b'<!DOCTYPE x [<!ENTITY a "b">]><d:multistatus xmlns:d="DAV:"/>'
    with pytest.raises(wds.WebDavError, match="DOCTYPE"):
        wds.parse_multistatus(evil, "https://nas.internal/dav/")


def test_oversized_propfind_response_is_rejected(dav_server, monkeypatch) -> None:
    monkeypatch.setattr(wds, "_MAX_PROPFIND_BYTES", 50)
    with pytest.raises(wds.WebDavError, match="上限"):
        wds.tool_list(_basic_config(dav_server), {"path": "/"})


def test_encoded_base_path_relative_href() -> None:
    assert (
        wds._href_to_relative(
            "/%E4%BA%91%E7%9B%98/dav/docs/x.md",
            "https://nas.internal/%E4%BA%91%E7%9B%98/dav/",
        )
        == "docs/x.md"
    )


def test_redirect_loop_hits_hop_limit(dav_server) -> None:
    with pytest.raises(wds.WebDavError, match="次数"):
        wds.tool_list(_basic_config(dav_server), {"path": "loop"})


class _EchoAuthHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        return

    def do_GET(self):  # noqa: N802
        auth = self.headers.get("Authorization") or "none"
        body = f"auth={auth}".encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture()
def echo_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _EchoAuthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def test_cross_origin_redirect_drops_authorization(
    dav_server, echo_server, monkeypatch
) -> None:
    target = f"http://127.0.0.1:{echo_server.server_address[1]}/echo"
    monkeypatch.setitem(_REDIRECT_TARGET, "url", target)
    status, _headers, body = wds.http_request(
        _basic_config(dav_server), "GET", f"{_base_url(dav_server)}hop"
    )
    assert status == 200
    assert body == b"auth=none"


def test_invalid_redirect_location_raises_webdav_error() -> None:
    config = wds.WebDavConfig.from_env(
        {"WEBDAV_BASE_URL": "https://nas.internal/dav/"}
    )
    with pytest.raises(wds.WebDavError, match="非法"):
        wds._resolve_redirect(
            config, "https://nas.internal/dav/a", "http://nas.internal:bad/x"
        )


def test_multistatus_rejects_utf16_doctype_entities() -> None:
    evil = (
        '<?xml version="1.0" encoding="utf-16"?>'
        '<!DOCTYPE x [<!ENTITY a "b">]><d:multistatus xmlns:d="DAV:"/>'
    ).encode("utf-16")
    with pytest.raises(wds.WebDavError, match="DOCTYPE"):
        wds.parse_multistatus(evil, "https://nas.internal/dav/")
