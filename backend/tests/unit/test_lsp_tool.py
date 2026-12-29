"""P5-T1：lsp 工具测试（假 LSP server 子进程，零外部依赖）。"""

from __future__ import annotations

import json
import sys
import time

import pytest

from backend.domain.tool_policy import ToolPolicy
from backend.tools.lsp_tool import (
    DEFAULT_LSP_SERVERS,
    LspTool,
    resolve_lsp_server,
    resolve_lsp_timeout,
)

pytestmark = pytest.mark.unit

_FAKE_SERVER = r"""
import json
import sys
import time


def read_message(stream):
    headers = {}
    while True:
        line = stream.readline()
        if not line:
            return None
        text = line.decode("ascii", "replace").strip()
        if not text:
            break
        if ":" in text:
            key, _, value = text.partition(":")
            headers[key.strip().lower()] = value.strip()
    length = int(headers.get("content-length", "0"))
    body = stream.read(length)
    if len(body) < length:
        return None
    return json.loads(body.decode("utf-8"))


def send(message):
    body = json.dumps(message).encode("utf-8")
    sys.stdout.buffer.write(("Content-Length: %d\r\n\r\n" % len(body)).encode("ascii"))
    sys.stdout.buffer.write(body)
    sys.stdout.buffer.flush()


def main():
    stdin = sys.stdin.buffer
    opened = None
    while True:
        message = read_message(stdin)
        if message is None:
            return
        method = message.get("method")
        msg_id = message.get("id")
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": msg_id, "result": {"capabilities": {}}})
        elif method == "shutdown":
            send({"jsonrpc": "2.0", "id": msg_id, "result": None})
        elif method == "exit":
            return
        elif method == "textDocument/didOpen":
            opened = message.get("params", {}).get("textDocument", {})
        elif msg_id is None:
            continue
        else:
            params = message.get("params", {})
            uri = opened.get("uri") if opened else ""
            text = (opened.get("text") if opened else "") or ""
            if method == "textDocument/definition":
                if "CRASH" in text:
                    sys.stderr.write("boom-crash from fake server\n")
                    sys.stderr.flush()
                    sys.exit(3)
                if "SLEEP" in text:
                    time.sleep(5)
                send({"jsonrpc": "2.0", "id": msg_id, "result": [{
                    "uri": uri,
                    "range": {"start": {"line": 1, "character": 2},
                              "end": {"line": 1, "character": 5}},
                }]})
            elif method == "textDocument/references":
                ctx = params.get("context", {})
                if ctx.get("includeDeclaration") is not True:
                    send({"jsonrpc": "2.0", "id": msg_id,
                          "error": {"code": -32602,
                                    "message": "includeDeclaration required"}})
                    continue
                send({"jsonrpc": "2.0", "id": msg_id, "result": [
                    {"uri": uri,
                     "range": {"start": {"line": 0, "character": 0},
                               "end": {"line": 0, "character": 4}}},
                    {"uri": uri,
                     "range": {"start": {"line": 2, "character": 1},
                               "end": {"line": 2, "character": 4}}},
                ]})
            elif method == "textDocument/implementation":
                send({"jsonrpc": "2.0", "id": msg_id, "result": None})
            elif method == "textDocument/hover":
                pos_line = params.get("position", {}).get("line")
                if pos_line == 9:
                    send({"jsonrpc": "2.0", "id": msg_id, "result": None})
                elif pos_line == 42:
                    send({"jsonrpc": "2.0", "id": msg_id,
                          "error": {"code": -32603, "message": "hover exploded"}})
                elif pos_line == 11:
                    send({"jsonrpc": "2.0", "id": msg_id, "result": {
                        "contents": {"kind": "markdown", "value": "x" * 20000},
                    }})
                else:
                    send({"jsonrpc": "2.0", "id": msg_id, "result": {
                        "contents": {"kind": "markdown", "value": "**hover text**"},
                    }})
            else:
                send({"jsonrpc": "2.0", "id": msg_id, "result": None})


if __name__ == "__main__":
    main()
"""


def _write_server(tmp_path):
    script = tmp_path / "fake_lsp_server.py"
    script.write_text(_FAKE_SERVER, encoding="utf-8")
    return script


def _env_for(monkeypatch, script, timeout="20"):
    monkeypatch.setenv(
        "SAGE_LSP_SERVERS",
        json.dumps(
            {
                ".py": {
                    "command": [sys.executable, "-u", str(script)],
                    "language_id": "python",
                }
            }
        ),
    )
    monkeypatch.setenv("SAGE_LSP_TIMEOUT", timeout)


def _workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "demo.py").write_text("import os\nx = os.path.join\n", encoding="utf-8")
    return ws


def _tool(ws):
    return LspTool(policy=ToolPolicy(workspace_root=str(ws)))


def test_definition_returns_normalized_locations(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    _env_for(monkeypatch, script)
    ws = _workspace(tmp_path)

    result = _tool(ws).execute(
        operation="goToDefinition", file_path="demo.py", line=2, character=3
    )

    assert result.success is True
    loc = result.content["locations"][0]
    assert loc["line"] == 2
    assert loc["character"] == 3
    assert loc["end_line"] == 2
    assert loc["end_character"] == 6
    assert "demo.py:2:3" in result.content["rendered"]
    assert result.content["operation"] == "goToDefinition"
    assert result.content["file"] == "demo.py"


def test_hover_markdown_contents(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    _env_for(monkeypatch, script)
    ws = _workspace(tmp_path)

    result = _tool(ws).execute(
        operation="hover", file_path="demo.py", line=2, character=3
    )

    assert result.success is True
    assert result.content["hover"]["contents"] == "**hover text**"
    assert "**hover text**" in result.content["rendered"]


def test_hover_null_gives_note(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    _env_for(monkeypatch, script)
    ws = _workspace(tmp_path)

    result = _tool(ws).execute(
        operation="hover", file_path="demo.py", line=10, character=1
    )

    assert result.success is True
    assert result.content["hover"] is None
    assert result.content["note"]


def test_find_references_includes_declaration_flag(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    _env_for(monkeypatch, script)
    ws = _workspace(tmp_path)

    result = _tool(ws).execute(
        operation="findReferences", file_path="demo.py", line=2, character=3
    )

    assert result.success is True
    assert len(result.content["locations"]) == 2


def test_unavailable_when_command_missing(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    monkeypatch.setenv(
        "SAGE_LSP_SERVERS",
        json.dumps(
            {
                ".py": {
                    "command": ["definitely-not-exist-lsp-xyz"],
                    "language_id": "python",
                }
            }
        ),
    )

    result = _tool(ws).execute(
        operation="goToDefinition", file_path="demo.py", line=1, character=1
    )

    assert result.success is False
    assert result.error_info["code"] == "lsp_unavailable"
    assert "symbol_search" in (result.error or "")


def test_unknown_extension_unavailable(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    _env_for(monkeypatch, script)
    ws = _workspace(tmp_path)
    (ws / "notes.txt").write_text("hi", encoding="utf-8")

    result = _tool(ws).execute(
        operation="goToDefinition", file_path="notes.txt", line=1, character=1
    )

    assert result.success is False
    assert result.error_info["code"] == "lsp_unavailable"


def test_path_outside_workspace_rejected(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    _env_for(monkeypatch, script)
    ws = _workspace(tmp_path)

    result = _tool(ws).execute(
        operation="goToDefinition", file_path="../outside.py", line=1, character=1
    )

    assert result.success is False
    assert "path_outside_workspace" in (result.error or "")


def test_missing_file_error(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    _env_for(monkeypatch, script)
    ws = _workspace(tmp_path)

    result = _tool(ws).execute(
        operation="goToDefinition", file_path="nope.py", line=1, character=1
    )

    assert result.success is False
    assert result.error_info["code"] == "lsp_file_error"


def test_invalid_operation_rejected(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    _env_for(monkeypatch, script)
    ws = _workspace(tmp_path)

    result = _tool(ws).execute(
        operation="bogus", file_path="demo.py", line=1, character=1
    )

    assert result.success is False
    assert result.error_info["code"] == "lsp_invalid_args"


def test_timeout_returns_lsp_timeout(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    _env_for(monkeypatch, script, timeout="0.4")
    ws = _workspace(tmp_path)
    (ws / "slow.py").write_text("# SLEEP\nx = 1\n", encoding="utf-8")

    started = time.monotonic()
    result = _tool(ws).execute(
        operation="goToDefinition", file_path="slow.py", line=1, character=1
    )
    elapsed = time.monotonic() - started

    assert result.success is False
    assert result.error_info["code"] == "lsp_timeout"
    assert elapsed < 3.0


def test_requires_workspace_root(tmp_path):
    tool = LspTool(policy=ToolPolicy())

    result = tool.execute(
        operation="goToDefinition", file_path="demo.py", line=1, character=1
    )

    assert result.success is False
    assert "workspace" in (result.error or "").lower()


def test_env_none_disables_servers(tmp_path, monkeypatch):
    ws = _workspace(tmp_path)
    monkeypatch.setenv("SAGE_LSP_SERVERS", "none")

    result = _tool(ws).execute(
        operation="goToDefinition", file_path="demo.py", line=1, character=1
    )

    assert result.success is False
    assert result.error_info["code"] == "lsp_unavailable"


def test_default_server_registry(monkeypatch):
    monkeypatch.delenv("SAGE_LSP_SERVERS", raising=False)
    assert ".py" in DEFAULT_LSP_SERVERS
    server = resolve_lsp_server(".py")
    assert server is not None
    assert server[1] == "python"
    assert resolve_lsp_server(".unknown-ext") is None


def test_timeout_resolution(monkeypatch):
    monkeypatch.delenv("SAGE_LSP_TIMEOUT", raising=False)
    assert resolve_lsp_timeout() == 20.0
    monkeypatch.setenv("SAGE_LSP_TIMEOUT", "1.5")
    assert resolve_lsp_timeout() == 1.5
    monkeypatch.setenv("SAGE_LSP_TIMEOUT", "abc")
    assert resolve_lsp_timeout() == 20.0


def test_json_rpc_error_returns_server_error(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    _env_for(monkeypatch, script)
    ws = _workspace(tmp_path)

    result = _tool(ws).execute(
        operation="hover", file_path="demo.py", line=43, character=1
    )

    assert result.success is False
    assert result.error_info["code"] == "lsp_server_error"
    assert "hover exploded" in (result.error or "")


def test_server_exit_carries_stderr_tail(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    _env_for(monkeypatch, script)
    ws = _workspace(tmp_path)
    (ws / "crash.py").write_text("# CRASH\nx = 1\n", encoding="utf-8")

    result = _tool(ws).execute(
        operation="goToDefinition", file_path="crash.py", line=1, character=1
    )

    assert result.success is False
    assert result.error_info["code"] == "lsp_server_error"
    assert "boom-crash" in (result.error or "")


def test_hover_contents_truncated(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    _env_for(monkeypatch, script)
    ws = _workspace(tmp_path)

    result = _tool(ws).execute(
        operation="hover", file_path="demo.py", line=12, character=1
    )

    assert result.success is True
    contents = result.content["hover"]["contents"]
    assert contents.endswith("…[已截断]")
    assert len(contents) < 17000
    assert result.content["rendered"] == contents


def test_invalid_env_override_falls_back_to_defaults(monkeypatch):
    monkeypatch.setenv("SAGE_LSP_SERVERS", json.dumps({".py": {"command": []}}))
    server = resolve_lsp_server(".py")
    assert server is not None
    assert server[0] == ["pyright-langserver", "--stdio"]
    # 空串按未设置处理，不禁用默认表
    monkeypatch.setenv("SAGE_LSP_SERVERS", "")
    assert resolve_lsp_server(".py") is not None
