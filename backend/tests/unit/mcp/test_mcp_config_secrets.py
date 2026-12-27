"""MCP 配置敏感值落盘加密（SecretBox）测试。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.mcp.config import (
    is_sensitive_field,
    load_user_server_configs,
    save_user_server_configs,
    upsert_user_server_config,
    validate_server_config,
)


@pytest.fixture()
def _secret_scheme(monkeypatch):
    monkeypatch.setenv("SAGE_SECRET_SCHEME", "test")


def _cfg(name: str = "webdav", **overrides):
    defaults = {
        "command": "python",
        "args": ("server.py",),
        "env": {
            "WEBDAV_PASSWORD": "s3cret-pw",
            "WEBDAV_BASE_URL": "https://nas.local/dav/",
            "PLAIN": "visible",
        },
        "headers": {"Authorization": "Bearer tok-123", "X-Trace": "trace-1"},
    }
    defaults.update(overrides)
    return validate_server_config(name=name, **defaults)


@pytest.mark.usefixtures("_secret_scheme")
def test_sensitive_fields_encrypted_on_disk(tmp_path: Path) -> None:
    path = tmp_path / "mcp_servers.json"
    save_user_server_configs([_cfg()], path=path)
    text = path.read_text(encoding="utf-8")
    raw = json.loads(text)
    entry = raw["servers"][0]
    assert entry["env"]["WEBDAV_PASSWORD"].startswith("enc:test:v1:")
    assert entry["headers"]["Authorization"].startswith("enc:test:v1:")
    assert entry["env"]["PLAIN"] == "visible"
    assert entry["headers"]["X-Trace"] == "trace-1"
    assert "s3cret-pw" not in text
    assert "tok-123" not in text


@pytest.mark.usefixtures("_secret_scheme")
def test_roundtrip_decrypts_to_plaintext(tmp_path: Path) -> None:
    path = tmp_path / "mcp_servers.json"
    save_user_server_configs([_cfg()], path=path)
    loaded = load_user_server_configs(path)
    assert len(loaded) == 1
    assert loaded[0].env["WEBDAV_PASSWORD"] == "s3cret-pw"
    assert loaded[0].headers["Authorization"] == "Bearer tok-123"
    assert loaded[0].env["WEBDAV_BASE_URL"] == "https://nas.local/dav/"
    assert loaded[0].env["PLAIN"] == "visible"


@pytest.mark.usefixtures("_secret_scheme")
def test_legacy_plaintext_loads_and_migrates_on_save(tmp_path: Path) -> None:
    path = tmp_path / "mcp_servers.json"
    legacy = {
        "version": 1,
        "servers": [
            {
                "name": "old",
                "command": "python",
                "args": ["s.py"],
                "env": {"API_TOKEN": "legacy-tok"},
                "headers": {},
            }
        ],
    }
    path.write_text(json.dumps(legacy), encoding="utf-8")

    loaded = load_user_server_configs(path)
    assert loaded[0].env["API_TOKEN"] == "legacy-tok"

    upsert_user_server_config(loaded[0], path=path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["servers"][0]["env"]["API_TOKEN"].startswith("enc:test:v1:")
    assert "legacy-tok" not in path.read_text(encoding="utf-8")


def test_decrypt_failure_keeps_ciphertext_without_crashing(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("SAGE_SECRET_SCHEME", "test")
    path = tmp_path / "mcp_servers.json"
    ciphertext = "enc:dpapi:v1:not-valid-here"
    bad = {
        "version": 1,
        "servers": [
            {
                "name": "bad",
                "command": "python",
                "args": ["s.py"],
                "env": {"WEBDAV_PASSWORD": ciphertext},
                "headers": {},
            }
        ],
    }
    path.write_text(json.dumps(bad), encoding="utf-8")

    loaded = load_user_server_configs(path)
    assert len(loaded) == 1
    # 解密失败保留原密文（不置空），避免后续保存把磁盘密文覆盖丢失
    assert loaded[0].env["WEBDAV_PASSWORD"] == ciphertext

    upsert_user_server_config(loaded[0], path=path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["servers"][0]["env"]["WEBDAV_PASSWORD"] == ciphertext


@pytest.mark.usefixtures("_secret_scheme")
def test_non_sensitive_enc_prefixed_value_is_not_decrypted(tmp_path: Path) -> None:
    path = tmp_path / "mcp_servers.json"
    cfg = validate_server_config(
        name="plain",
        command="python",
        args=("s.py",),
        env={"MODE": "enc:test:v1:aGVsbG8="},
    )
    save_user_server_configs([cfg], path=path)
    loaded = load_user_server_configs(path)
    assert loaded[0].env["MODE"] == "enc:test:v1:aGVsbG8="


def test_scheme_none_keeps_plaintext(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SAGE_SECRET_SCHEME", "none")
    path = tmp_path / "mcp_servers.json"
    save_user_server_configs([_cfg()], path=path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["servers"][0]["env"]["WEBDAV_PASSWORD"] == "s3cret-pw"


def test_is_sensitive_field_markers() -> None:
    assert is_sensitive_field("Authorization") is True
    assert is_sensitive_field("WEBDAV_PASSWORD") is True
    assert is_sensitive_field("X-API-Key") is True
    assert is_sensitive_field("WEBDAV_BASE_URL") is False
