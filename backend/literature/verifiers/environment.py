"""网络环境检测：外部互联网可达 / 内网 / 纯离线。

用于在流水线启动时决定哪些验证器需要启用。检测成本低（单次短超时
socket 连接），结果按进程缓存；环境变量 ``SAGE_LITERATURE_NETWORK`` 可以
强制指定。
"""

from __future__ import annotations

import os
import socket
import threading
from enum import Enum
from typing import Callable, Optional

_ENV_VAR = "SAGE_LITERATURE_NETWORK"
_DEFAULT_PROBE_HOST = "api.crossref.org"
_DEFAULT_PROBE_PORT = 443
_DEFAULT_TIMEOUT_S = 2.0


class NetworkEnvironment(str, Enum):
    """可达性分档。

    ``EXTERNAL`` 表示公共学术 API 可达；``OFFLINE`` 表示连公共 DNS 都不通
    或用户显式指定；``INTRANET`` 只能由配置/环境变量显式开启。
    """

    EXTERNAL = "external"
    INTRANET = "intranet"
    OFFLINE = "offline"


_lock = threading.Lock()
_cached_environment: Optional[NetworkEnvironment] = None


def _parse_env(value: Optional[str]) -> Optional[NetworkEnvironment]:
    if not value:
        return None
    normalized = value.strip().lower()
    for member in NetworkEnvironment:
        if member.value == normalized:
            return member
    return None


def _default_probe(timeout: float = _DEFAULT_TIMEOUT_S) -> bool:
    """公共学术 API 是否可达（DNS + TCP 握手）。"""
    try:
        with socket.create_connection(
            (_DEFAULT_PROBE_HOST, _DEFAULT_PROBE_PORT), timeout=timeout
        ):
            return True
    except OSError:
        return False


def detect_environment(
    probe: Optional[Callable[[], bool]] = None,
    timeout: float = _DEFAULT_TIMEOUT_S,
    use_cache: bool = True,
) -> NetworkEnvironment:
    """返回当前网络环境。

    优先级：
    1. ``SAGE_LITERATURE_NETWORK`` 环境变量（强制，CI / 容器常用）。
    2. 进程内缓存（首次调用后 memoize）。
    3. ``probe`` 函数（默认向公共学术 API 做 TCP 探测）。
    """
    global _cached_environment

    forced = _parse_env(os.environ.get(_ENV_VAR))
    if forced is not None:
        return forced

    with _lock:
        if use_cache and _cached_environment is not None:
            return _cached_environment
        effective_probe = probe or (lambda: _default_probe(timeout=timeout))
        env = NetworkEnvironment.EXTERNAL if effective_probe() else NetworkEnvironment.OFFLINE
        if use_cache:
            _cached_environment = env
        return env


def reset_environment_cache() -> None:
    """清除进程内缓存，强制下次探测重跑（测试 / 网络切换后使用）。"""
    global _cached_environment
    with _lock:
        _cached_environment = None
