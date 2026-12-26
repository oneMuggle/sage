#!/usr/bin/env python3
"""Sage WebDAV MCP 服务器原型（stdio / newline-delimited JSON-RPC 2.0）。

把内网 WebDAV 云盘以 MCP 工具暴露给 Sage（Settings → MCP 中配置 stdio 命令）。
零第三方依赖（仅标准库），任意 Python 3.8+ 可运行。

工具：
- ``webdav_list``  列目录（PROPFIND Depth: 1）
- ``webdav_stat``  单条目元数据（PROPFIND Depth: 0）
- ``webdav_read``  读取文本文件（GET，超限截断）

配置（环境变量；敏感值在 Sage 侧 SecretBox 加密落盘，由 MCP 客户端注入子进程）：
- ``WEBDAV_BASE_URL``        必填，云盘根地址（如 https://nas.internal/dav/）
- ``WEBDAV_USERNAME`` / ``WEBDAV_PASSWORD``  Basic 认证（成对）
- ``WEBDAV_BEARER_TOKEN``    Bearer 令牌（与 Basic 二选一，Bearer 优先）
- ``WEBDAV_VERIFY_TLS``      ``1``（默认）校验证书；内网自签证书设 ``0``
- ``WEBDAV_TIMEOUT``         单请求超时秒，默认 30
- ``WEBDAV_MAX_READ_BYTES``  ``webdav_read`` 单次上限，默认 262144
- ``WEBDAV_ALLOWED_HOSTS``   逗号分隔 host 白名单；缺省仅允许 BASE_URL 的 host

协议：每行一条 JSON-RPC 消息（与 Sage backend/mcp/client.py 的 stdio 客户端
一致）。工具错误以 MCP ``isError`` 结果返回；配置错误写 stderr 后以退出码 1
结束（Sage 侧 MCP 池会将其标记为 FAILED 并保留 stderr 尾部）。
"""

from __future__ import annotations

import base64
import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

SERVER_NAME = "sage-webdav-mcp"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSION = "2024-11-05"
_DAV = "{DAV:}"
_MAX_PROPFIND_BYTES = 8 * 1024 * 1024
_MAX_LIST_ENTRIES = 500
_PROPFIND_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop>'
    "<d:displayname/><d:resourcetype/><d:getcontentlength/>"
    "<d:getlastmodified/><d:getetag/>"
    "</d:prop></d:propfind>"
)


class WebDavError(Exception):
    """云盘请求/解析失败（转为 MCP isError 结果返回）。"""


def _env_flag(env: Dict[str, str], name: str, default: bool) -> bool:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _normalize_host_entry(raw: str) -> str:
    """白名单条目归一化：小写、去端口（``nas:5006`` → ``nas``）。"""
    entry = raw.strip().lower()
    if not entry:
        return ""
    try:
        host = urllib.parse.urlsplit(f"//{entry}").hostname
    except ValueError:
        host = None
    return (host or entry).lower()


class WebDavConfig:
    """一次进程生命周期内的云盘连接配置。"""

    def __init__(
        self,
        base_url: str,
        headers: Dict[str, str],
        timeout: float,
        verify_tls: bool,
        max_read_bytes: int,
        allowed_hosts: Tuple[str, ...],
    ) -> None:
        self.base_url = base_url
        self.headers = headers
        self.timeout = timeout
        self.verify_tls = verify_tls
        self.max_read_bytes = max_read_bytes
        self.allowed_hosts = allowed_hosts

    @classmethod
    def from_env(cls, environ: Optional[Dict[str, str]] = None) -> "WebDavConfig":
        env = os.environ if environ is None else environ
        base_url = (env.get("WEBDAV_BASE_URL") or "").strip()
        if not base_url:
            raise WebDavError("WEBDAV_BASE_URL 未配置")
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise WebDavError("WEBDAV_BASE_URL 必须是 http(s):// 地址")
        if not base_url.endswith("/"):
            base_url += "/"
        headers: Dict[str, str] = {}
        token = (env.get("WEBDAV_BEARER_TOKEN") or "").strip()
        username = env.get("WEBDAV_USERNAME") or ""
        password = env.get("WEBDAV_PASSWORD") or ""
        if token:
            headers["Authorization"] = f"Bearer {token}"
        elif username:
            raw = f"{username}:{password}".encode("utf-8")
            headers["Authorization"] = (
                "Basic " + base64.b64encode(raw).decode("ascii")
            )
        try:
            timeout = float(env.get("WEBDAV_TIMEOUT") or 30)
        except ValueError:
            timeout = 30.0
        try:
            max_read = int(env.get("WEBDAV_MAX_READ_BYTES") or 262144)
        except ValueError:
            max_read = 262144
        base_host = parsed.hostname.lower()
        raw_hosts = (env.get("WEBDAV_ALLOWED_HOSTS") or "").strip()
        if raw_hosts:
            allowed = tuple(
                entry
                for entry in (_normalize_host_entry(h) for h in raw_hosts.split(","))
                if entry
            )
        else:
            allowed = (base_host,)
        if base_host not in allowed:
            raise WebDavError(
                f"WEBDAV_ALLOWED_HOSTS 未包含 WEBDAV_BASE_URL 的 host: {base_host}"
            )
        return cls(
            base_url=base_url,
            headers=headers,
            timeout=timeout,
            verify_tls=_env_flag(env, "WEBDAV_VERIFY_TLS", True),
            max_read_bytes=max(1, max_read),
            allowed_hosts=allowed,
        )


def _check_host(config: WebDavConfig, url: str) -> None:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if host not in config.allowed_hosts:
        raise WebDavError(
            f"host 不在 WEBDAV_ALLOWED_HOSTS 白名单内: {host or '(空)'}"
        )


def resolve_url(config: WebDavConfig, path: str) -> str:
    """把云盘内相对路径拼到 base URL 下。

    拒绝 ``..`` 段、NUL、反斜杠；对每段做百分号编码；校验 host 白名单。
    查询串/片段被忽略（工具只操作文件路径）。
    """
    raw = (path or "/").split("?", 1)[0].split("#", 1)[0]
    raw = urllib.parse.unquote(raw)
    if "\x00" in raw or "\\" in raw:
        raise WebDavError("路径包含非法字符")
    segments: List[str] = []
    for segment in raw.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            raise WebDavError("路径不允许包含 ..")
        segments.append(segment)
    quoted = "/".join(urllib.parse.quote(seg, safe="") for seg in segments)
    url = (
        config.base_url.rstrip("/") + "/" + quoted if quoted else config.base_url
    )
    _check_host(config, url)
    return url


def _href_to_relative(href: str, base_url: str) -> str:
    """把 PROPFIND href 归一化为相对 base_url 路径（无前后斜杠）。"""
    parsed = urllib.parse.urlsplit(href)
    path = urllib.parse.unquote(parsed.path or "/")
    base_path = urllib.parse.unquote(urllib.parse.urlsplit(base_url).path or "/")
    if not base_path.endswith("/"):
        base_path += "/"
    if path.startswith(base_path):
        rel = path[len(base_path):]
    else:
        rel = path.lstrip("/")
    return rel.strip("/")


_MAX_REDIRECTS = 5
_REDIRECT_CODES = (301, 302, 303, 307, 308)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁用 urllib 默认自动跟随。

    默认 handler 对非 GET/HEAD/POST（如 PROPFIND）直接报错，且会把
    Authorization 头原样带到重定向目标。3xx 统一抛 HTTPError，由
    http_request 的显式重定向循环处理（保留 method/body，逐跳校验
    scheme / host / 凭据）。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def _resolve_redirect(config: WebDavConfig, current_url: str, location: str) -> str:
    """解析并校验重定向目标：仅 http(s)、禁止 https→http 降级、host 白名单。"""
    try:
        next_url = urllib.parse.urljoin(current_url, location)
        parsed = urllib.parse.urlsplit(next_url)
        _ = parsed.port  # 端口非法会抛 ValueError
    except ValueError:
        raise WebDavError("重定向目标非法") from None
    if parsed.scheme not in ("http", "https"):
        raise WebDavError(f"重定向目标协议不允许: {parsed.scheme}")
    current_scheme = urllib.parse.urlsplit(current_url).scheme
    if current_scheme == "https" and parsed.scheme != "https":
        raise WebDavError("拒绝 https→http 重定向降级")
    _check_host(config, next_url)
    return next_url


def _same_origin(a: str, b: str) -> bool:
    try:
        pa, pb = urllib.parse.urlsplit(a), urllib.parse.urlsplit(b)
        return (pa.scheme, pa.hostname, pa.port) == (pb.scheme, pb.hostname, pb.port)
    except ValueError:
        return False


def _ssl_context(verify_tls: bool) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if not verify_tls:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def http_request(
    config: WebDavConfig,
    method: str,
    url: str,
    *,
    body: Optional[bytes] = None,
    extra_headers: Optional[Dict[str, str]] = None,
    max_bytes: Optional[int] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    """发一个 HTTP 请求，显式处理 3xx 重定向（保留 method/body）。

    重定向逐跳校验：仅 http(s)、禁止 https→http 降级、host 白名单；
    跨 origin 时丢弃 Authorization 头。``max_bytes`` 给定时最多读
    ``max_bytes + 1`` 字节（多读 1 字节供调用方判断是否截断）。
    """
    headers: Dict[str, str] = {
        "User-Agent": f"{SERVER_NAME}/{SERVER_VERSION}",
        **config.headers,
    }
    if extra_headers:
        headers.update(extra_headers)
    current_url = url
    for hop in range(_MAX_REDIRECTS + 1):
        request = urllib.request.Request(
            current_url, data=body, method=method, headers=headers
        )
        handlers: List[Any] = [_NoRedirectHandler()]
        if current_url.lower().startswith("https://"):
            handlers.append(
                urllib.request.HTTPSHandler(context=_ssl_context(config.verify_tls))
            )
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(request, timeout=config.timeout) as response:
                _check_host(config, response.geturl())
                data = (
                    response.read()
                    if max_bytes is None
                    else response.read(max_bytes + 1)
                )
                lowered = {k.lower(): v for k, v in response.headers.items()}
                return int(response.status), lowered, data
        except urllib.error.HTTPError as exc:
            location = exc.headers.get("Location") if exc.headers else None
            if exc.code in _REDIRECT_CODES and location:
                if hop >= _MAX_REDIRECTS:
                    raise WebDavError("重定向次数超过上限") from None
                next_url = _resolve_redirect(config, current_url, location)
                if not _same_origin(current_url, next_url):
                    headers.pop("Authorization", None)
                current_url = next_url
                continue
            raise WebDavError(f"HTTP {exc.code}: {exc.reason}") from None
        except urllib.error.URLError as exc:
            raise WebDavError(f"连接失败: {exc.reason}") from None
        except (OSError, ValueError) as exc:
            raise WebDavError(f"请求失败: {type(exc).__name__}: {exc}") from None
    raise WebDavError("重定向次数超过上限")


def _contains_dtd_declaration(xml_bytes: bytes) -> bool:
    """DOCTYPE/ENTITY 检测（大小写不敏感，兼容 UTF-16 BOM / 零字节特征）。

    标准库 ElementTree 不防实体展开放大（billion laughs）：解析前拒绝。
    """
    samples = [xml_bytes]
    if xml_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings: Tuple[str, ...] = ("utf-16",)
    elif xml_bytes[:4].count(b"\x00") >= 2:
        encodings = ("utf-16-le", "utf-16-be")
    else:
        encodings = ()
    for encoding in encodings:
        try:
            samples.append(xml_bytes.decode(encoding, errors="ignore").encode("utf-8"))
        except (LookupError, UnicodeError):
            continue
    for sample in samples:
        upper = sample.upper()
        if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
            return True
    return False


def parse_multistatus(xml_bytes: bytes, base_url: str) -> List[Dict[str, Any]]:
    """解析 PROPFIND 207 响应，返回条目列表（含 path/name/is_dir/size/etag/modified）。"""
    if _contains_dtd_declaration(xml_bytes):
        raise WebDavError("PROPFIND 响应包含不允许的 DOCTYPE/ENTITY 声明")
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise WebDavError(f"PROPFIND 响应不是合法 XML: {exc}") from None
    entries: List[Dict[str, Any]] = []
    for response in root.findall(f"{_DAV}response"):
        href_el = response.find(f"{_DAV}href")
        href = (href_el.text or "").strip() if href_el is not None else ""
        if not href:
            continue
        entry: Dict[str, Any] = {
            "path": _href_to_relative(href, base_url),
            "name": "",
            "is_dir": False,
            "size": None,
            "etag": None,
            "modified": None,
        }
        for propstat in response.findall(f"{_DAV}propstat"):
            status_el = propstat.find(f"{_DAV}status")
            status_text = (status_el.text or "") if status_el is not None else ""
            if " 200" not in status_text:
                continue
            prop = propstat.find(f"{_DAV}prop")
            if prop is None:
                continue
            resourcetype = prop.find(f"{_DAV}resourcetype")
            if (
                resourcetype is not None
                and resourcetype.find(f"{_DAV}collection") is not None
            ):
                entry["is_dir"] = True
            displayname = prop.findtext(f"{_DAV}displayname")
            if displayname:
                entry["name"] = displayname
            size_text = prop.findtext(f"{_DAV}getcontentlength")
            if size_text and size_text.strip().isdigit():
                entry["size"] = int(size_text.strip())
            etag = prop.findtext(f"{_DAV}getetag")
            if etag:
                entry["etag"] = etag.strip()
            modified = prop.findtext(f"{_DAV}getlastmodified")
            if modified:
                entry["modified"] = modified.strip()
        if not entry["name"]:
            entry["name"] = entry["path"].rsplit("/", 1)[-1] or "/"
        entries.append(entry)
    return entries


def _propfind(config: WebDavConfig, url: str, depth: str) -> List[Dict[str, Any]]:
    status, _headers, payload = http_request(
        config,
        "PROPFIND",
        url,
        body=_PROPFIND_BODY.encode("utf-8"),
        extra_headers={
            "Depth": depth,
            "Content-Type": "application/xml; charset=utf-8",
        },
        max_bytes=_MAX_PROPFIND_BYTES,
    )
    if len(payload) > _MAX_PROPFIND_BYTES:
        raise WebDavError("PROPFIND 响应超过大小上限")
    if status not in (200, 207):
        raise WebDavError(f"PROPFIND 返回非预期状态: {status}")
    return parse_multistatus(payload, config.base_url)


def tool_list(config: WebDavConfig, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """列目录（Depth: 1），排除自身条目；目录在前、按名排序。"""
    path = str(arguments.get("path") or "/")
    url = resolve_url(config, path)
    entries = _propfind(config, url, "1")
    self_rel = _href_to_relative(url, config.base_url)
    children = [e for e in entries if e["path"] != self_rel]
    children.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
    truncated = len(children) > _MAX_LIST_ENTRIES
    return {
        "path": "/" + self_rel if self_rel else "/",
        "entries": children[:_MAX_LIST_ENTRIES],
        "truncated": truncated,
    }


def tool_stat(config: WebDavConfig, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """单条目元数据（Depth: 0）。"""
    path = str(arguments.get("path") or "")
    if not path.strip():
        raise WebDavError("path 必填")
    url = resolve_url(config, path)
    entries = _propfind(config, url, "0")
    if not entries:
        raise WebDavError(f"未找到条目: {path}")
    rel = _href_to_relative(url, config.base_url)
    for entry in entries:
        if entry["path"] == rel:
            return entry
    return entries[0]


def tool_read(config: WebDavConfig, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """读取文件内容（GET）；超过上限截断并标注 truncated。"""
    path = str(arguments.get("path") or "")
    if not path.strip():
        raise WebDavError("path 必填")
    url = resolve_url(config, path)
    limit = config.max_read_bytes
    raw_limit = arguments.get("max_bytes")
    if isinstance(raw_limit, (int, float)) and raw_limit > 0:
        limit = max(1, min(int(raw_limit), config.max_read_bytes))
    status, headers, payload = http_request(config, "GET", url, max_bytes=limit)
    if status not in (200, 206):
        raise WebDavError(f"GET 返回非预期状态: {status}")
    truncated = len(payload) > limit
    text = payload[:limit].decode("utf-8", errors="replace")
    return {
        "path": path,
        "content_type": headers.get("content-type", ""),
        "size": headers.get("content-length"),
        "truncated": truncated,
        "text": text,
    }


TOOLS: List[Dict[str, Any]] = [
    {
        "name": "webdav_list",
        "description": "列出 WebDAV 云盘目录内容（PROPFIND Depth 1）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "云盘内相对路径，默认 /（云盘根）",
                }
            },
        },
    },
    {
        "name": "webdav_stat",
        "description": "读取 WebDAV 云盘单个条目的元数据（大小/修改时间/etag/是否目录）",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "云盘内相对路径"}},
            "required": ["path"],
        },
    },
    {
        "name": "webdav_read",
        "description": "读取 WebDAV 云盘文件内容（文本，超限截断）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "云盘内相对路径"},
                "max_bytes": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "本次最多读取字节数（受服务端 WEBDAV_MAX_READ_BYTES 上限约束）",
                },
            },
            "required": ["path"],
        },
    },
]


def _ok_result(data: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "content": [
            {"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}
        ],
        "isError": False,
    }


def _error_result(message: str) -> Dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def _dispatch_tool(
    config: WebDavConfig, name: str, arguments: Dict[str, Any]
) -> Dict[str, Any]:
    if name == "webdav_list":
        return tool_list(config, arguments)
    if name == "webdav_stat":
        return tool_stat(config, arguments)
    if name == "webdav_read":
        return tool_read(config, arguments)
    raise WebDavError(f"未知工具: {name}")


def handle_message(config: WebDavConfig, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """处理一条 JSON-RPC 消息；通知（无 id）返回 None。"""
    if "id" not in message:
        return None
    msg_id = message["id"]
    method = message.get("method")
    params = message.get("params") or {}
    if not isinstance(params, dict):
        params = {}

    if method == "initialize":
        result: Dict[str, Any] = {
            "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        }
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": "Invalid params"},
            }
        try:
            result = _ok_result(_dispatch_tool(config, name, arguments))
        except WebDavError as exc:
            result = _error_result(str(exc))
        except Exception as exc:  # noqa: BLE001 — 工具错误不崩协议循环
            result = _error_result(f"内部错误: {type(exc).__name__}")
    elif method == "ping":
        result = {}
    else:
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _send(message: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _force_utf8_stdio() -> None:
    """Windows 管道默认按 locale 编码；Sage MCP 客户端固定 UTF-8，强制对齐。

    stdin/stderr 用 errors=replace 兜底畸形输入，避免解码异常击穿协议循环。
    """
    for name, errors in (
        ("stdin", "replace"),
        ("stdout", "strict"),
        ("stderr", "replace"),
    ):
        stream = getattr(sys, name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors=errors)
        except (ValueError, OSError):
            pass


def main() -> int:
    _force_utf8_stdio()
    try:
        config = WebDavConfig.from_env()
    except WebDavError as exc:
        sys.stderr.write(f"[webdav-mcp] 配置错误: {exc}\n")
        sys.stderr.flush()
        return 1
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(message, dict):
            continue
        reply = handle_message(config, message)
        if reply is not None:
            _send(reply)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
