# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容
"""M5(v6)：Provider 原生压缩在 LLMClient 的接线测试。

覆盖 review 阶段补的两块：
- H1：``chat()`` / ``chat_stream()`` 两条 HTTP 路径都必须把 Anthropic beta
  header（或其他 provider 额外 header）合入请求；默认路径（未配置原生压缩）
  不应携带 Anthropic 原生头（2026-12-24 起仍会携带代理超时预算头
  ``X-Sage-LLM-Timeout-S``，见 docs/technical/101）。
- H3：``_detect_native_compaction_rejection`` 优先使用调用方传入的
  ``model_id``，仅在缺失时回退到解析 httpx 异常中的 request body。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest

from backend.chat.native_compaction import (
    _REJECTED_MODELS,
    clear_native_compaction_rejections,
)
from backend.core.legacy.llm_client import (
    LLM_REQUEST_TIMEOUT_HEADER,
    LLMClient,
    LLMConfig,
    _detect_native_compaction_rejection,
)
from backend.model_catalog.context import (
    MODEL_NATIVE_COMPACTION,
    NativeCompactionConfig,
)

pytestmark = pytest.mark.unit


# ── 共用 fixture ────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _clean_rejections():
    clear_native_compaction_rejections()
    yield
    clear_native_compaction_rejections()


@pytest.fixture()
def ok_response():
    """200 非流式 OK 响应 mock。"""
    resp = AsyncMock()
    resp.status_code = 200
    resp.json = lambda: {"choices": [{"message": {"content": "ok"}}], "usage": {}}
    resp.raise_for_status = lambda: None
    return resp


# ── H1：headers 注入 ────────────────────────────────────────────────────


class TestChatNativeHeaders:
    """chat() 非流式路径应把 anthropic beta header 传给 httpx。"""

    @pytest.mark.asyncio()
    async def test_chat_passes_anthropic_beta_header(self, ok_response):
        cfg = NativeCompactionConfig(
            enabled=True, dialect="anthropic_messages", compact_threshold=150_000,
        )
        MODEL_NATIVE_COMPACTION["test-ant-h1"] = cfg
        try:
            client = LLMClient(
                LLMConfig(
                    provider="claude",
                    api_key="test-key",
                    base_url="https://api.example.com/v1",
                    model="test-ant-h1-model",
                    context_window=200_000,
                )
            )
            with patch.object(client, "_get_client") as mock_get_client:
                mock_http = AsyncMock()
                mock_http.post = AsyncMock(return_value=ok_response)
                mock_get_client.return_value = mock_http

                await client.chat([{"role": "user", "content": "hi"}])

                call_kwargs = mock_http.post.call_args.kwargs
                headers = call_kwargs.get("headers")
                assert headers is not None
                assert headers["Anthropic-Beta"] == "context-management-2025-06-27"
                assert LLM_REQUEST_TIMEOUT_HEADER in headers
                assert "context_management" in call_kwargs["json"]
        finally:
            del MODEL_NATIVE_COMPACTION["test-ant-h1"]

    @pytest.mark.asyncio()
    async def test_chat_omits_headers_kwarg_when_disabled(self, ok_response):
        """默认路径（无原生压缩配置）不应携带 Anthropic 原生头；仅剩代理超时预算头。"""
        client = LLMClient(
            LLMConfig(
                provider="openai",
                api_key="test-key",
                base_url="https://api.example.com/v1",
                model="gpt-3.5-turbo",
            )
        )
        with patch.object(client, "_get_client") as mock_get_client:
            mock_http = AsyncMock()
            mock_http.post = AsyncMock(return_value=ok_response)
            mock_get_client.return_value = mock_http

            await client.chat([{"role": "user", "content": "hi"}])

            call_kwargs = mock_http.post.call_args.kwargs
            headers = call_kwargs.get("headers", {})
            assert "Anthropic-Beta" not in headers
            assert set(headers) == {LLM_REQUEST_TIMEOUT_HEADER}


class TestChatStreamNativeHeaders:
    """chat_stream() 流式路径应把 anthropic beta header 传给 client.stream。"""

    @pytest.mark.asyncio()
    async def test_chat_stream_passes_anthropic_beta_header(self):
        cfg = NativeCompactionConfig(
            enabled=True, dialect="anthropic_messages", compact_threshold=150_000,
        )
        MODEL_NATIVE_COMPACTION["test-ant-stream"] = cfg
        try:
            client = LLMClient(
                LLMConfig(
                    provider="claude",
                    api_key="test-key",
                    base_url="https://api.example.com/v1",
                    model="test-ant-stream-model",
                    context_window=200_000,
                )
            )

            stream_response = AsyncMock()
            stream_response.status_code = 200
            stream_response.raise_for_status = lambda: None

            async def _aiter_lines():
                yield "data: " + '{"choices":[{"delta":{"content":"ok"}}]}'
                yield "data: [DONE]"

            stream_response.aiter_lines = _aiter_lines
            stream_cm = AsyncMock()
            stream_cm.__aenter__ = AsyncMock(return_value=stream_response)
            stream_cm.__aexit__ = AsyncMock(return_value=False)

            with patch.object(client, "_get_client") as mock_get_client:
                mock_http = AsyncMock()
                mock_http.stream = Mock(return_value=stream_cm)
                mock_get_client.return_value = mock_http

                chunks = []
                async for chunk in client.chat_stream(
                    [{"role": "user", "content": "hi"}]
                ):
                    chunks.append(chunk)
                assert chunks == ["ok"]

                call_kwargs = mock_http.stream.call_args.kwargs
                headers = call_kwargs.get("headers")
                assert headers is not None
                assert headers["Anthropic-Beta"] == "context-management-2025-06-27"
                assert LLM_REQUEST_TIMEOUT_HEADER in headers
        finally:
            del MODEL_NATIVE_COMPACTION["test-ant-stream"]


# ── H3：_detect_native_compaction_rejection 的 model_id 来源 ────────────


class TestDetectNativeCompactionRejection:
    """模型拒绝标记的 model_id 优先级。"""

    def test_explicit_model_id_wins(self):
        """调用方传入的 model_id 应被标记，不解析 request body。"""
        exc = httpx.HTTPStatusError("400", request=Mock(), response=Mock())
        body_text = "Error: Unknown parameter: 'context_management'"
        _detect_native_compaction_rejection(
            exc, body_text, model_id="caller-supplied-model",
        )
        assert "caller-supplied-model" in _REJECTED_MODELS

    def test_fallback_to_request_body_when_model_id_missing(self):
        """缺失 model_id 时从 httpx 异常的 request body 解析。"""
        import json
        request = Mock()
        request.content = json.dumps({"model": "body-extracted-model"}).encode()
        response = Mock()
        response.request = request
        exc = httpx.HTTPStatusError("400", request=request, response=response)
        body_text = "Unknown parameter: 'context_management'"
        _detect_native_compaction_rejection(exc, body_text)
        assert "body-extracted-model" in _REJECTED_MODELS

    def test_no_mark_when_text_is_unrelated(self):
        """错误文本不命中 native compaction rejection 时不应标记任何模型。"""
        exc = httpx.HTTPStatusError("400", request=Mock(), response=Mock())
        _detect_native_compaction_rejection(
            exc, "Error: Invalid API key", model_id="m-x",
        )
        assert "m-x" not in _REJECTED_MODELS

    def test_no_mark_when_nothing_to_identify_model(self):
        """既无 model_id 又无法解析 body 时静默忽略。"""
        request = Mock()
        request.content = b""
        response = Mock()
        response.request = request
        exc = httpx.HTTPStatusError("400", request=request, response=response)
        body_text = "Unknown parameter: 'context_management'"
        _detect_native_compaction_rejection(exc, body_text)
        assert len(_REJECTED_MODELS) == 0
