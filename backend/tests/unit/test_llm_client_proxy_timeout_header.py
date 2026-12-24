"""LLM 请求超时预算头（X-Sage-LLM-Timeout-S）与流中断文案测试（2026-12-24）。

覆盖：
1. ``chat()`` / ``chat_stream()`` / ``chat_stream_events()`` 在 use_proxy=True 时
   携带预算头（值为本次尝试的超时）；
2. use_proxy=False（单测直连）不携带该头；
3. ``RemoteProtocolError`` 的错误文案保留原始 httpx 文本并追加可操作提示。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest

from backend.core.errors import LLMError, LLMErrorType
from backend.core.legacy.llm_client import (
    LLM_REQUEST_TIMEOUT_HEADER,
    LLMClient,
    LLMConfig,
)

pytestmark = pytest.mark.unit

_MESSAGES = [{"role": "user", "content": "hi"}]

_SSE_OK = [
    'data: {"choices":[{"delta":{"content":"ok"}}]}',
    "data: [DONE]",
]


@pytest.fixture(autouse=True)
def _single_attempt_no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """失败路径只跑 1 次尝试，避免重试退避拖慢单测。"""
    monkeypatch.setenv("SAGE_LLM_RETRY_MAX_ATTEMPTS", "1")
    monkeypatch.setenv("SAGE_LLM_RETRY_BASE_DELAY_S", "0")


def _make_client(use_proxy: bool = True, timeout: int = 60) -> LLMClient:
    client = LLMClient(
        LLMConfig(
            provider="openai",
            api_key="test-key",
            base_url="https://api.example.com/v1",
            model="gpt-3.5-turbo",
            timeout=timeout,
            use_proxy=use_proxy,
        )
    )
    # 固定动态超时，断言头值不依赖 token 估算实现
    client.config.compute_dynamic_timeout = lambda _messages: 123  # type: ignore[method-assign]
    return client


def _chat_ok_response() -> AsyncMock:
    resp = AsyncMock()
    resp.status_code = 200
    resp.raise_for_status = Mock()
    resp.json = Mock(
        return_value={"choices": [{"message": {"content": "ok"}}], "usage": {}}
    )
    return resp


class _StreamCM:
    status_code = 200

    def __init__(self, lines):
        self._lines = lines

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def raise_for_status(self) -> None:
        return None

    async def aiter_lines(self):
        for line in self._lines:
            yield line


@pytest.mark.asyncio()
async def test_chat_sends_proxy_timeout_header() -> None:
    client = _make_client(use_proxy=True)
    with patch.object(client, "_get_client") as mock_get_client:
        mock_http = AsyncMock()
        mock_http.post = AsyncMock(return_value=_chat_ok_response())
        mock_get_client.return_value = mock_http

        await client.chat(_MESSAGES)

        headers = mock_http.post.call_args.kwargs["headers"]
        assert headers[LLM_REQUEST_TIMEOUT_HEADER] == "123.0"


@pytest.mark.asyncio()
async def test_chat_direct_omits_proxy_timeout_header() -> None:
    client = _make_client(use_proxy=False)
    with patch.object(client, "_get_client") as mock_get_client:
        mock_http = AsyncMock()
        mock_http.post = AsyncMock(return_value=_chat_ok_response())
        mock_get_client.return_value = mock_http

        await client.chat(_MESSAGES)

        assert "headers" not in mock_http.post.call_args.kwargs


@pytest.mark.asyncio()
async def test_chat_stream_events_sends_proxy_timeout_header() -> None:
    client = _make_client(use_proxy=True)
    client.config.compute_dynamic_timeout = lambda _messages: 222  # type: ignore[method-assign]
    with patch.object(client, "_get_client") as mock_get_client:
        mock_http = Mock()
        mock_http.stream = Mock(side_effect=lambda *a, **kw: _StreamCM(_SSE_OK))
        mock_get_client.return_value = mock_http

        events = [evt async for evt in client.chat_stream_events(_MESSAGES)]

    headers = mock_http.stream.call_args.kwargs["headers"]
    assert headers[LLM_REQUEST_TIMEOUT_HEADER] == "222.0"
    assert any(kind == "content_delta" for kind, _ in events)


@pytest.mark.asyncio()
async def test_chat_stream_sends_proxy_timeout_header() -> None:
    client = _make_client(use_proxy=True, timeout=75)
    with patch.object(client, "_get_client") as mock_get_client:
        mock_http = Mock()
        mock_http.stream = Mock(side_effect=lambda *a, **kw: _StreamCM(_SSE_OK))
        mock_get_client.return_value = mock_http

        chunks = [chunk async for chunk in client.chat_stream(_MESSAGES)]

    assert chunks == ["ok"]
    headers = mock_http.stream.call_args.kwargs["headers"]
    assert headers[LLM_REQUEST_TIMEOUT_HEADER] == "75.0"


@pytest.mark.asyncio()
async def test_remote_protocol_error_message_includes_actionable_hint() -> None:
    client = _make_client(use_proxy=True)
    with patch.object(client, "_get_client") as mock_get_client:
        mock_http = AsyncMock()
        mock_http.post = AsyncMock(
            side_effect=httpx.RemoteProtocolError(
                "peer closed connection without sending complete message body "
                "(incomplete chunked read)"
            )
        )
        mock_get_client.return_value = mock_http

        with pytest.raises(LLMError) as exc_info:
            await client.chat(_MESSAGES)

    assert exc_info.value.type == LLMErrorType.NETWORK
    assert "incomplete chunked read" in exc_info.value.message
    assert "上游网关" in exc_info.value.message
