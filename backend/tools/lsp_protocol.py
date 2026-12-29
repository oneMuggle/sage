# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容，保留 typing 注解
"""LSP 协议层纯函数（P5-T1；对标 deepseek-harness lsp-stdio framing + tool-lsp）。

把 LSP 传输面的机械部分与语言服务器进程管理（``lsp_tool.py``）解耦：

- Content-Length 帧编解码（``encode_message`` / ``read_message``）；
- ``file://`` URI ↔ 本地路径（percent-encoding；Windows 盘符）；
- 1-based 工具坐标 ↔ 0-based LSP 坐标（模型侧 1-based，线协议 0-based）；
- ``textDocument/definition`` / ``references`` / ``implementation`` /
  ``hover`` 的结果归一化（Location | Location[] | LocationLink[]；
  MarkupContent | MarkedString | MarkedString[]），以及渲染为
  ``path:line:character`` 文本行。

纯函数、零 IO、零进程。Python 3.8 兼容（win7 LTS）。
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional
from urllib.parse import quote, unquote

#: 模型侧闭集四操作（对标 deepseek-harness LspOperation）
LSP_OPERATIONS = (
    "goToDefinition",
    "findReferences",
    "goToImplementation",
    "hover",
)

#: LSP 头段上限（防御坏服务器无限头）
MAX_HEADER_BYTES = 65536
#: 单条 LSP 消息正文上限（防御内存耗尽）
MAX_MESSAGE_BYTES = 8 * 1024 * 1024

__all__ = [
    "LSP_OPERATIONS",
    "MAX_HEADER_BYTES",
    "MAX_MESSAGE_BYTES",
    "LspProtocolError",
    "encode_message",
    "format_locations",
    "from_lsp_position",
    "normalize_hover",
    "normalize_locations",
    "path_to_uri",
    "read_message",
    "to_lsp_position",
    "uri_to_path",
]


class LspProtocolError(Exception):
    """LSP 基础协议帧畸形 / 超限 / 非法 JSON。"""


def encode_message(message: Dict[str, Any]) -> bytes:
    """一条 JSON-RPC 消息 → ``Content-Length: N\\r\\n\\r\\n<utf-8 json>``。"""
    body = json.dumps(message, ensure_ascii=False).encode("utf-8")
    header = ("Content-Length: %d\r\n\r\n" % len(body)).encode("ascii")
    return header + body


def read_message(stream: Any) -> Optional[Dict[str, Any]]:
    """从字节流读一条 Content-Length 帧；流在消息边界 EOF → None。"""
    headers: Dict[str, str] = {}
    header_bytes = 0
    while True:
        line = stream.readline()
        if not line:
            if not headers:
                return None
            raise LspProtocolError("unexpected EOF in LSP header")
        header_bytes += len(line)
        if header_bytes > MAX_HEADER_BYTES:
            raise LspProtocolError(
                f"LSP header exceeded {MAX_HEADER_BYTES} bytes"
            )
        text = line.decode("ascii", "replace").strip()
        if not text:
            break
        if ":" in text:
            key, _, value = text.partition(":")
            headers[key.strip().lower()] = value.strip()
    raw_length = headers.get("content-length")
    if raw_length is None:
        raise LspProtocolError("missing Content-Length header")
    try:
        length = int(raw_length)
    except (TypeError, ValueError):
        raise LspProtocolError(
            f"invalid Content-Length header: {raw_length!r}"
        ) from None
    if length < 0 or length > MAX_MESSAGE_BYTES:
        raise LspProtocolError(
            "LSP message body too large: %d (max %d)" % (length, MAX_MESSAGE_BYTES)
        )
    body = stream.read(length)
    if body is None or len(body) < length:
        raise LspProtocolError("unexpected EOF in LSP body")
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise LspProtocolError("malformed JSON in LSP body") from None
    # review M8: JSON-RPC 消息根必须是对象——null 帧会与 EOF 哨兵混淆，
    # 非 dict 帧会让调用方 .get 抛未捕获异常。
    if not isinstance(parsed, dict):
        raise LspProtocolError("LSP message root is not a JSON object")
    return parsed


def path_to_uri(path: str) -> str:
    """本地路径 → ``file://`` URI（percent-encode；Windows 盘符 file:///C:/...）。"""
    absolute = os.path.abspath(path)
    if os.name == "nt":
        absolute = absolute.replace("\\", "/")
        if not absolute.startswith("/"):
            absolute = "/" + absolute
    return "file://" + quote(absolute, safe="/:")


def uri_to_path(uri: str) -> str:
    """``file://`` URI → 本地路径；非 file URI 原样返回。"""
    if not isinstance(uri, str):
        return ""
    if not uri.startswith("file://"):
        return uri
    raw = unquote(uri[len("file://") :])
    if os.name == "nt":
        if raw.startswith("/") and len(raw) > 2 and raw[2] == ":":
            raw = raw[1:]
        raw = raw.replace("/", "\\")
    return raw


def to_lsp_position(line: int, character: int) -> Dict[str, int]:
    """工具侧 1-based 坐标 → LSP 0-based 坐标。"""
    return {"line": int(line) - 1, "character": int(character) - 1}


def from_lsp_position(position: Any) -> Dict[str, int]:
    """LSP 0-based 坐标 → 工具侧 1-based 坐标。"""
    pos = position if isinstance(position, dict) else {}
    try:
        line = int(pos.get("line", 0))
    except (TypeError, ValueError):
        line = 0
    try:
        character = int(pos.get("character", 0))
    except (TypeError, ValueError):
        character = 0
    return {"line": line + 1, "character": character + 1}


def _range_to_bounds(range_obj: Any) -> Dict[str, int]:
    range_dict = range_obj if isinstance(range_obj, dict) else {}
    start = from_lsp_position(range_dict.get("start"))
    end = from_lsp_position(range_dict.get("end"))
    return {
        "line": start["line"],
        "character": start["character"],
        "end_line": end["line"],
        "end_character": end["character"],
    }


def normalize_locations(result: Any) -> List[Dict[str, Any]]:
    """definition/references/implementation 结果归一化（1-based 坐标）。

    兼容 ``Location`` / ``Location[]`` / ``LocationLink[]`` / ``None``；
    返回 ``[{uri, line, character, end_line, end_character}]``。
    """
    if result is None:
        return []
    entries = result if isinstance(result, list) else [result]
    locations: List[Dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        uri = entry.get("uri") or entry.get("targetUri")
        if not uri:
            continue
        range_obj = (
            entry.get("range")
            or entry.get("targetSelectionRange")
            or entry.get("targetRange")
        )
        bounds = _range_to_bounds(range_obj)
        locations.append({"uri": str(uri), **bounds})
    return locations


def _marked_text(item: Any) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        value = item.get("value")
        if isinstance(value, str):
            return value
    return ""


def normalize_hover(result: Any) -> Optional[Dict[str, Any]]:
    """hover 结果归一化；null / 非 dict → None。"""
    if not isinstance(result, dict):
        return None
    contents = result.get("contents")
    pieces: List[str] = []
    if isinstance(contents, str):
        pieces.append(contents)
    elif isinstance(contents, dict):
        pieces.append(_marked_text(contents))
    elif isinstance(contents, list):
        for item in contents:
            pieces.append(_marked_text(item))
    hover: Dict[str, Any] = {"contents": "\n".join(p for p in pieces if p)}
    range_obj = result.get("range")
    if isinstance(range_obj, dict):
        hover.update(_range_to_bounds(range_obj))
    return hover


def format_locations(locations: List[Dict[str, Any]], workspace_root: str) -> str:
    """位置列表 → 每行 ``path:line:character``（工作区内转相对路径）。"""
    root = os.path.abspath(workspace_root) if workspace_root else ""
    lines: List[str] = []
    for location in locations or []:
        path = uri_to_path(str(location.get("uri") or ""))
        display = path
        if root and path:
            try:
                rel = os.path.relpath(path, root)
                # review L10: 只把 ".." 或 "../x" 视为工作区外，避免误伤 "..foo.py"
                outside = (
                    rel == ".."
                    or rel.startswith(".." + os.sep)
                    or (bool(os.altsep) and rel.startswith(".." + str(os.altsep)))
                )
                if not outside:
                    display = rel
            except ValueError:
                pass
        lines.append(
            "{}:{}:{}".format(display, location.get("line"), location.get("character"))
        )
    return "\n".join(lines)
