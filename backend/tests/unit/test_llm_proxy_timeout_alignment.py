"""LLM 代理超时预算头对齐（2026-12-24）单元测试。

覆盖：
1. ``_request_upstream_timeout_seconds``：预算头解析 + 宽限 + 夹取 + 回退
2. ``_safe_exception_summary``：日志摘要脱敏（URL / Authorization / Bearer / 限长）
3. ``_client_for_resolved_address(timeout_seconds=...)``：超时透传到 httpx 客户端
4. ``_proxy_streaming(..., upstream_timeout_s=...)``：流式路径使用对齐后的超时
5. 流式上游中断日志：包含异常类型与脱敏摘要（不泄露 URL/凭据）
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from backend.api import llm_proxy_routes as routes

pytestmark = pytest.mark.unit


class _Repo:
    def __init__(self, payload: object) -> None:
        self._payload = payload

    def get_json(self, key: str) -> object:
        assert key == "app_settings"
        return self._payload


def _with_settings(payload: object):
    return patch(
        "backend.data.settings_repo.SettingsRepository",
        lambda: _Repo(payload),
    )


@pytest.fixture(autouse=True)
def _no_timeout_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SAGE_LLM_PROXY_TIMEOUT_S", raising=False)


# ---------------------------------------------------------------------------
# 1. 预算头解析
# ---------------------------------------------------------------------------


def test_budget_header_adds_grace() -> None:
    with _with_settings({}):
        assert routes._request_upstream_timeout_seconds("300") == 305.0


def test_small_budget_gets_grace() -> None:
    with _with_settings({}):
        assert routes._request_upstream_timeout_seconds("0.5") == 5.5


def test_budget_header_clamped_to_upper_bound() -> None:
    with _with_settings({}):
        assert routes._request_upstream_timeout_seconds("99999999") == 21600.0


@pytest.mark.parametrize("bad", [None, "", "abc", "0", "-5", "nan", "inf"])
def test_invalid_header_falls_back_to_setting(bad: object) -> None:
    with _with_settings({"llmProxyTimeoutS": 120}):
        assert routes._request_upstream_timeout_seconds(bad) == 120.0


def test_missing_header_falls_back_to_default_60s() -> None:
    with _with_settings({}):
        assert routes._request_upstream_timeout_seconds(None) == 60.0


# ---------------------------------------------------------------------------
# 2. 异常摘要脱敏
# ---------------------------------------------------------------------------


def test_exception_summary_redacts_urls_and_credentials() -> None:
    exc = RuntimeError(
        "failed for https://user:pass@host.example.com/v1?token=secret "
        "Authorization: Bearer auth-secret"
    )
    summary = routes._safe_exception_summary(exc)
    assert "user:pass" not in summary
    assert "token=secret" not in summary
    assert "auth-secret" not in summary
    assert "<url>" in summary
    assert "<redacted>" in summary


def test_exception_summary_truncates() -> None:
    summary = routes._safe_exception_summary(RuntimeError("x" * 500))
    assert len(summary) <= 200
    assert summary.endswith("...")


def test_exception_summary_handles_empty_message() -> None:
    assert routes._safe_exception_summary(RuntimeError()) == ""


# ---------------------------------------------------------------------------
# 3/4. 超时透传
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_client_for_resolved_address_uses_explicit_timeout() -> None:
    client = routes._client_for_resolved_address("8.8.8.8", timeout_seconds=305.0)
    try:
        assert client.timeout.read == 305.0
        assert client.timeout.connect == 305.0
    finally:
        await client.aclose()


class _FakeResponse:
    status_code = 200
    headers = {"content-type": "text/event-stream"}
    is_success = True

    async def aiter_bytes(self):
        yield b"data: {}\n\n"


class _FakeRequestContext:
    async def __aenter__(self):
        return _FakeResponse()

    async def __aexit__(self, *args):
        return False


class _FakeClient:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def stream(self, *args, **kwargs):
        return _FakeRequestContext()


def _capture_streaming_timeout(monkeypatch: pytest.MonkeyPatch) -> dict:
    captured: dict = {}

    def fake_builder(address, timeout_seconds=None):
        captured["timeout_seconds"] = timeout_seconds
        return _FakeClient()

    monkeypatch.setattr(routes, "_client_for_resolved_address", fake_builder)
    return captured


@pytest.mark.asyncio()
async def test_proxy_streaming_uses_aligned_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture_streaming_timeout(monkeypatch)
    response = await routes._proxy_streaming(
        "http://upstream.example.com/v1/chat/completions",
        "POST",
        {},
        b"{}",
        resolved_address="8.8.8.8",
        upstream_timeout_s=305.0,
    )
    async for _chunk in response.body_iterator:
        pass
    assert captured["timeout_seconds"] == 305.0


@pytest.mark.asyncio()
async def test_proxy_streaming_falls_back_to_setting_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture_streaming_timeout(monkeypatch)
    with _with_settings({"llmProxyTimeoutS": 120}):
        response = await routes._proxy_streaming(
            "http://upstream.example.com/v1/chat/completions",
            "POST",
            {},
            b"{}",
            resolved_address="8.8.8.8",
        )
        async for _chunk in response.body_iterator:
            pass
    assert captured["timeout_seconds"] == 120.0


# ---------------------------------------------------------------------------
# 5. 流式中断日志脱敏 + 异常摘要
# ---------------------------------------------------------------------------


class _InterruptingResponse:
    status_code = 200
    headers = {"content-type": "text/event-stream"}
    is_success = True

    async def aiter_bytes(self):
        yield b"data: first\n\n"
        raise RuntimeError(
            "boom https://user:pass@host.example.com/v1?token=secret "
            "Authorization: Bearer auth-secret"
        )


class _InterruptingContext:
    async def __aenter__(self):
        return _InterruptingResponse()

    async def __aexit__(self, *args):
        return False


class _InterruptingClient(_FakeClient):
    def stream(self, *args, **kwargs):
        return _InterruptingContext()


@pytest.mark.asyncio()
async def test_streaming_interrupt_log_includes_sanitized_summary(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    def fake_builder(address, timeout_seconds=None):
        return _InterruptingClient()

    monkeypatch.setattr(routes, "_client_for_resolved_address", fake_builder)
    response = await routes._proxy_streaming(
        "http://upstream.example.com/v1/chat/completions",
        "POST",
        {},
        b"{}",
        resolved_address="8.8.8.8",
    )
    with caplog.at_level(logging.WARNING), pytest.raises(
        RuntimeError, match="boom"
    ):
        await _consume_body(response)
    assert "llm_proxy streaming upstream interrupted" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "boom" in caplog.text
    for secret in ("user:pass", "token=secret", "auth-secret"):
        assert secret not in caplog.text


async def _consume_body(response) -> list:
    """消费 StreamingResponse 的 body_iterator 到结束。"""
    return [chunk async for chunk in response.body_iterator]
