"""Tests for backend.cli.web 的 host 相关辅助（从 test_cli_web 拆出）。"""
from __future__ import annotations

from typing import List

import pytest

from backend.cli import web


class _Resp:
    status = 200

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


def test_build_web_url_uses_configured_host() -> None:
    assert web.build_web_url(8765, "t", "192.168.1.10") == "http://192.168.1.10:8765/?token=t"


def test_build_web_url_maps_wildcard_host_to_loopback() -> None:
    assert web.build_web_url(8765, "t", "0.0.0.0") == "http://127.0.0.1:8765/?token=t"


def test_build_web_url_brackets_ipv6_host() -> None:
    assert web.build_web_url(8765, "t", "::1") == "http://[::1]:8765/?token=t"


def test_prepare_runtime_env_probes_configured_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: List[str] = []

    def _probe(port: int, host: str = "127.0.0.1") -> bool:
        seen.append(host)
        return True

    monkeypatch.setattr(web, "_port_is_free", _probe)
    env = {"PYTHON_BACKEND_PORT": "8765", "SAGE_BACKEND_HOST": "192.168.1.10"}
    web.prepare_runtime_env(env)
    assert seen == ["192.168.1.10"]


def test_prepare_runtime_env_backend_url_follows_configured_host() -> None:
    env = {"PYTHON_BACKEND_PORT": "9100", "SAGE_BACKEND_HOST": "192.168.1.10"}
    web.prepare_runtime_env(env, is_free=lambda _p: True)
    assert env["BACKEND_URL"] == "http://192.168.1.10:9100"


def test_prepare_runtime_env_backend_url_maps_wildcard_host() -> None:
    env = {"PYTHON_BACKEND_PORT": "9100", "SAGE_BACKEND_HOST": "0.0.0.0"}
    web.prepare_runtime_env(env, is_free=lambda _p: True)
    assert env["BACKEND_URL"] == "http://127.0.0.1:9100"


def test_wait_for_health_uses_configured_host() -> None:
    seen: List[str] = []

    def _opener(url: str, **_kwargs: object) -> _Resp:
        seen.append(url)
        return _Resp()

    assert web.wait_for_health(8765, host="10.0.0.5", timeout=1.0, opener=_opener) is True
    assert seen == ["http://10.0.0.5:8765/health"]
