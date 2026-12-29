"""P5-T1：LSP 协议层纯函数测试（backend/tools/lsp_protocol.py）。"""

from __future__ import annotations

import io
import json
import os

import pytest

from backend.tools.lsp_protocol import (
    LSP_OPERATIONS,
    LspProtocolError,
    encode_message,
    format_locations,
    from_lsp_position,
    normalize_hover,
    normalize_locations,
    path_to_uri,
    read_message,
    to_lsp_position,
    uri_to_path,
)

pytestmark = pytest.mark.unit


def test_operations_closed_union():
    assert LSP_OPERATIONS == (
        "goToDefinition",
        "findReferences",
        "goToImplementation",
        "hover",
    )


def test_encode_message_framing():
    msg = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"name": "中文"}}
    framed = encode_message(msg)
    header, sep, body = framed.partition(b"\r\n\r\n")
    assert sep == b"\r\n\r\n"
    assert header.startswith(b"Content-Length: ")
    declared = int(header.split(b":", 1)[1].strip())
    assert declared == len(body)
    assert json.loads(body.decode("utf-8")) == msg


def test_read_message_roundtrip_and_eof():
    msg1 = {"jsonrpc": "2.0", "id": 1, "result": None}
    msg2 = {
        "jsonrpc": "2.0",
        "method": "textDocument/publishDiagnostics",
        "params": {"uri": "file:///x.py"},
    }
    stream = io.BytesIO(encode_message(msg1) + encode_message(msg2))
    assert read_message(stream) == msg1
    assert read_message(stream) == msg2
    assert read_message(stream) is None


def test_read_message_rejects_bad_header():
    stream = io.BytesIO(b"Not-A-Content-Length: 5\r\n\r\nhello")
    with pytest.raises(LspProtocolError):
        read_message(stream)


def test_read_message_rejects_oversize_body():
    stream = io.BytesIO(b"Content-Length: 999999999\r\n\r\n{}")
    with pytest.raises(LspProtocolError):
        read_message(stream)


def test_read_message_rejects_non_dict_body():
    """review M8：JSON 根必须对象——null/数组/标量帧 → 协议错误（非 EOF 哨兵）。"""
    for body in (b"null", b"[1, 2]", b"42"):
        stream = io.BytesIO(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        with pytest.raises(LspProtocolError):
            read_message(stream)


def test_path_uri_roundtrip(tmp_path):
    p = tmp_path / "目录 with space" / "demo.py"
    p.parent.mkdir(parents=True)
    p.write_text("print(1)\n", encoding="utf-8")
    uri = path_to_uri(str(p))
    assert uri.startswith("file://")
    assert " " not in uri
    back = uri_to_path(uri)
    assert os.path.normcase(back) == os.path.normcase(os.path.abspath(str(p)))


def test_uri_to_path_passthrough_for_non_file():
    assert uri_to_path("untitled:Untitled-1") == "untitled:Untitled-1"


def test_position_conversions():
    assert to_lsp_position(2, 3) == {"line": 1, "character": 2}
    assert from_lsp_position({"line": 1, "character": 2}) == {"line": 2, "character": 3}


def test_normalize_locations_variants():
    loc = {
        "uri": "file:///a.py",
        "range": {"start": {"line": 1, "character": 2}, "end": {"line": 3, "character": 4}},
    }
    expected = [
        {
            "uri": "file:///a.py",
            "line": 2,
            "character": 3,
            "end_line": 4,
            "end_character": 5,
        }
    ]
    assert normalize_locations(loc) == expected
    assert normalize_locations([loc]) == expected
    link = {
        "targetUri": "file:///b.py",
        "targetRange": {
            "start": {"line": 0, "character": 0},
            "end": {"line": 1, "character": 0},
        },
        "targetSelectionRange": {
            "start": {"line": 5, "character": 1},
            "end": {"line": 5, "character": 4},
        },
    }
    assert normalize_locations([link]) == [
        {
            "uri": "file:///b.py",
            "line": 6,
            "character": 2,
            "end_line": 6,
            "end_character": 5,
        }
    ]
    assert normalize_locations(None) == []


def test_normalize_hover_variants():
    assert normalize_hover(None) is None
    assert normalize_hover({"contents": "plain text"}) == {"contents": "plain text"}
    markdown = {"contents": {"kind": "markdown", "value": "**hi**"}}
    assert normalize_hover(markdown)["contents"] == "**hi**"
    marked = {
        "contents": [{"language": "python", "value": "def f(): ..."}, "more"]
    }
    assert normalize_hover(marked)["contents"] == "def f(): ...\nmore"
    ranged = {
        "contents": "x",
        "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}},
    }
    out = normalize_hover(ranged)
    assert out["line"] == 1
    assert out["character"] == 1
    assert out["end_line"] == 1
    assert out["end_character"] == 2


def test_format_locations_relativizes_workspace(tmp_path):
    root = str(tmp_path)
    inside_path = tmp_path / "pkg" / "mod.py"
    inside_path.parent.mkdir(parents=True)
    inside_path.write_text("x = 1\n", encoding="utf-8")
    inside = {
        "uri": path_to_uri(str(inside_path)),
        "line": 10,
        "character": 4,
        "end_line": 10,
        "end_character": 9,
    }
    outside = {
        "uri": path_to_uri("/opt/other/lib.py"),
        "line": 1,
        "character": 1,
        "end_line": 1,
        "end_character": 2,
    }
    text = format_locations([inside, outside], root)
    normalized = text.replace("\\", "/")
    assert "pkg/mod.py:10:4" in normalized
    assert "/opt/other/lib.py:1:1" in normalized
