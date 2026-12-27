"""Web / 后端 host 与 URL 换算辅助（从 backend.cli.web 拆出，控制文件行数）。"""
from __future__ import annotations

import socket
import urllib.parse
from typing import Optional

from backend.config import backend_connect_host


def display_host(host: Optional[str]) -> str:
    """监听地址 → URL 主机段：通配回落 127.0.0.1，IPv6 字面量加方括号。"""
    return backend_connect_host({"SAGE_BACKEND_HOST": host} if host else None)


def build_web_url(port: int, token: str, host: Optional[str] = None) -> str:
    """Return the browser URL carrying the local auth token as a query param."""
    quoted = urllib.parse.quote(token, safe="")
    return f"http://{display_host(host)}:{port}/?token={quoted}"


def port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    # No SO_REUSEADDR: on Windows that can let us "bind" an already-listening
    # port, defeating the purpose of the probe.
    bind_host = (host or "").strip() or "127.0.0.1"
    family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((bind_host, port))
        except OSError:
            return False
    return True
