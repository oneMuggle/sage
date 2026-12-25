
from backend.config import (
    DEFAULT_BACKEND_HOST,
    backend_connect_host,
    backend_host,
    is_web_mode,
)


def test_is_web_mode_returns_false_by_default(monkeypatch):
    monkeypatch.delenv("SAGE_WEB_MODE", raising=False)
    assert is_web_mode() is False


def test_is_web_mode_returns_true_when_env_set(monkeypatch):
    monkeypatch.setenv("SAGE_WEB_MODE", "1")
    assert is_web_mode() is True


def test_backend_host_defaults_to_loopback(monkeypatch):
    monkeypatch.delenv("SAGE_BACKEND_HOST", raising=False)
    assert backend_host() == DEFAULT_BACKEND_HOST == "127.0.0.1"


def test_backend_host_blank_env_falls_back_to_loopback(monkeypatch):
    monkeypatch.setenv("SAGE_BACKEND_HOST", "   ")
    assert backend_host() == "127.0.0.1"


def test_backend_host_reads_env_value(monkeypatch):
    monkeypatch.setenv("SAGE_BACKEND_HOST", " 0.0.0.0 ")
    assert backend_host() == "0.0.0.0"


def test_backend_host_accepts_explicit_mapping():
    assert backend_host({"SAGE_BACKEND_HOST": "192.168.1.10"}) == "192.168.1.10"
    assert backend_host({}) == "127.0.0.1"


def test_backend_connect_host_maps_wildcard_to_loopback():
    assert backend_connect_host({"SAGE_BACKEND_HOST": "0.0.0.0"}) == "127.0.0.1"
    assert backend_connect_host({"SAGE_BACKEND_HOST": "::"}) == "127.0.0.1"


def test_backend_connect_host_keeps_specific_host_and_brackets_ipv6():
    assert backend_connect_host({"SAGE_BACKEND_HOST": "192.168.1.10"}) == "192.168.1.10"
    assert backend_connect_host({"SAGE_BACKEND_HOST": "::1"}) == "[::1]"
    assert backend_connect_host({}) == "127.0.0.1"
