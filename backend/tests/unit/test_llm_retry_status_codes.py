# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""额外重试状态码（llmRetryStatusCodes）行为测试（2026-12-22）。

覆盖:
- 谓词 ``_is_retryable_error``：内置类型 / UNKNOWN+命中配置 / non_retryable /
  401 / CONTEXT_OVERFLOW 排除
- 分类 ``_raise_classified_error``：通用 400/403 可重试、溢出 400、
  图片不支持 400、代理安全拦截 403 的 non_retryable 标记
- ``_should_failover`` 与配置状态码一致
- ``chat()`` / ``chat_stream_events()`` 端到端：400 勾选后重试、未勾选不重试、
  403 默认重试、溢出 400 不重试
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from backend.core.errors import LLMError, LLMErrorType
from backend.core.legacy.llm_client import (
    LLMClient,
    LLMConfig,
    _is_retryable_error,
)

pytestmark = pytest.mark.unit


def _make_client() -> LLMClient:
    return LLMClient(
        LLMConfig(
            provider="openai",
            api_key="test-key",
            base_url="https://api.example.com/v1",
            model="gpt-3.5-turbo",
        )
    )


def _status_error(status: int, body: str = "") -> httpx.HTTPStatusError:
    response = MagicMock()
    response.status_code = status
    response.headers = {}
    response.text = body
    return httpx.HTTPStatusError("http error", request=MagicMock(), response=response)


def _ok_post_response(payload: dict) -> MagicMock:
    response = MagicMock()
    response.raise_for_status = MagicMock()
    response.json = MagicMock(return_value=payload)
    return response


def _wire_post(client: LLMClient, outcomes: list) -> MagicMock:
    mock_http = MagicMock()
    mock_http.post = AsyncMock(side_effect=outcomes)
    client._get_client = lambda: mock_http  # type: ignore[method-assign]
    return mock_http


_CHAT_OK = {
    "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
    "model": "gpt-3.5-turbo",
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}


def _sse_ctx(chunks: list):
    lines = [f"data: {json.dumps(c)}" if isinstance(c, dict) else c for c in chunks]
    body = "\n\n".join(lines) + "\n\n"
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status = MagicMock()

    async def aiter_lines():
        for ln in body.split("\n"):
            if ln != "":
                yield ln

    response.aiter_lines = aiter_lines
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=response)
    ctx.__aexit__ = AsyncMock(return_value=None)
    return ctx


def _sse_error_ctx(status: int, body: str = ""):
    response = MagicMock()
    response.status_code = status
    response.aread = AsyncMock(return_value=None)
    response.raise_for_status = MagicMock(side_effect=_status_error(status, body))
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=response)
    ctx.__aexit__ = AsyncMock(return_value=None)
    return ctx


def _wire_stream(client: LLMClient, ctx_list: list) -> MagicMock:
    mock_http = MagicMock()
    calls = {"n": 0}

    def stream(*args, **kwargs):
        ctx = ctx_list[min(calls["n"], len(ctx_list) - 1)]
        calls["n"] += 1
        return ctx

    mock_http.stream = MagicMock(side_effect=stream)
    client._get_client = lambda: mock_http  # type: ignore[method-assign]
    return mock_http


# ---------------------------------------------------------------------------
# 谓词 _is_retryable_error
# ---------------------------------------------------------------------------


class TestIsRetryableError:
    def test_builtin_types_always_retryable(self):
        for err_type in (
            LLMErrorType.RATE_LIMITED,
            LLMErrorType.SERVER_ERROR,
            LLMErrorType.TIMEOUT,
            LLMErrorType.NETWORK,
        ):
            assert _is_retryable_error(LLMError(err_type, "x"), frozenset())

    def test_unknown_with_configured_status_is_retryable(self):
        err = LLMError(LLMErrorType.UNKNOWN, "LLM HTTP 错误: 400", status_code=400)
        assert _is_retryable_error(err, frozenset({400}))

    def test_unknown_with_unconfigured_status_not_retryable(self):
        err = LLMError(LLMErrorType.UNKNOWN, "LLM HTTP 错误: 400", status_code=400)
        assert not _is_retryable_error(err, frozenset({403}))

    def test_non_retryable_flag_excludes(self):
        err = LLMError(
            LLMErrorType.UNKNOWN, "x", status_code=400, non_retryable=True
        )
        assert not _is_retryable_error(err, frozenset({400}))

    def test_auth_failed_never_retryable_even_if_configured(self):
        err = LLMError(LLMErrorType.AUTH_FAILED, "x", status_code=401)
        assert not _is_retryable_error(err, frozenset({401}))

    def test_context_overflow_never_retryable_even_if_configured(self):
        err = LLMError(LLMErrorType.CONTEXT_OVERFLOW, "x", status_code=400)
        assert not _is_retryable_error(err, frozenset({400}))


# ---------------------------------------------------------------------------
# 分类标记
# ---------------------------------------------------------------------------


class TestClassificationMarkers:
    @staticmethod
    def _classify(status: int, body: str = "") -> LLMError:
        with pytest.raises(LLMError) as exc_info:
            LLMClient._raise_classified_error(_status_error(status, body))
        return exc_info.value

    def test_generic_400_is_unknown_retryable_capable(self):
        err = self._classify(400)
        assert err.type == LLMErrorType.UNKNOWN
        assert err.status_code == 400
        assert err.non_retryable is False

    def test_generic_403_is_unknown_retryable_capable(self):
        err = self._classify(403, "forbidden")
        assert err.type == LLMErrorType.UNKNOWN
        assert err.status_code == 403
        assert err.non_retryable is False

    def test_context_overflow_marker_400_stays_context_overflow(self):
        err = self._classify(400, "This model's maximum context length is 8192 tokens")
        assert err.type == LLMErrorType.CONTEXT_OVERFLOW
        assert err.status_code == 400

    def test_image_unsupported_400_marked_non_retryable(self):
        err = self._classify(400, "invalid image_url: model does not support image input")
        assert err.type == LLMErrorType.UNKNOWN
        assert err.non_retryable is True

    def test_blocked_provider_target_403_marked_non_retryable(self):
        err = self._classify(
            403, '{"detail": {"type": "blocked_provider_target", "message": "x"}}'
        )
        assert err.type == LLMErrorType.UNKNOWN
        assert err.status_code == 403
        assert err.non_retryable is True


# ---------------------------------------------------------------------------
# _should_failover 与配置状态码一致
# ---------------------------------------------------------------------------


class TestShouldFailover:
    def test_configured_status_code_failover_eligible(self):
        err = LLMError(LLMErrorType.UNKNOWN, "400", status_code=400)
        assert LLMClient._should_failover(err, retry_status_codes=frozenset({400}))

    def test_unconfigured_status_code_not_failover(self):
        err = LLMError(LLMErrorType.UNKNOWN, "400", status_code=400)
        assert not LLMClient._should_failover(err, retry_status_codes=frozenset({403}))

    def test_403_still_failover_without_config(self):
        err = LLMError(LLMErrorType.UNKNOWN, "403", status_code=403)
        assert LLMClient._should_failover(err, retry_status_codes=frozenset())

    def test_auth_failed_failover(self):
        err = LLMError(LLMErrorType.AUTH_FAILED, "x", status_code=401)
        assert LLMClient._should_failover(err, retry_status_codes=frozenset())

    def test_nothing_yielded_false_blocks_failover(self):
        err = LLMError(LLMErrorType.UNKNOWN, "400", status_code=400)
        assert not LLMClient._should_failover(
            err, nothing_yielded=False, retry_status_codes=frozenset({400})
        )

    def test_non_retryable_blocks_failover(self):
        err = LLMError(
            LLMErrorType.UNKNOWN, "403", status_code=403, non_retryable=True
        )
        assert not LLMClient._should_failover(err, retry_status_codes=frozenset({403}))


# ---------------------------------------------------------------------------
# chat() 端到端
# ---------------------------------------------------------------------------


class TestChatRetriesConfiguredStatusCodes:
    @pytest.mark.asyncio()
    async def test_chat_retries_configured_400_then_succeeds(self, monkeypatch):
        monkeypatch.setenv("SAGE_LLM_RETRY_BASE_DELAY_S", "0")
        monkeypatch.setenv("SAGE_LLM_RETRY_MAX_ATTEMPTS", "3")
        monkeypatch.setenv("SAGE_LLM_RETRY_STATUS_CODES", "400,403")
        client = _make_client()
        mock_http = _wire_post(
            client, [_status_error(400), _ok_post_response(_CHAT_OK)]
        )

        result = await client.chat([{"role": "user", "content": "hi"}])

        assert result.content == "ok"
        assert mock_http.post.await_count == 2

    @pytest.mark.asyncio()
    async def test_chat_no_retry_on_unconfigured_400(self, monkeypatch):
        monkeypatch.setenv("SAGE_LLM_RETRY_BASE_DELAY_S", "0")
        monkeypatch.setenv("SAGE_LLM_RETRY_STATUS_CODES", "403")
        client = _make_client()
        mock_http = _wire_post(client, [_status_error(400)])

        with pytest.raises(LLMError) as exc_info:
            await client.chat([{"role": "user", "content": "hi"}])

        assert exc_info.value.status_code == 400
        assert mock_http.post.await_count == 1

    @pytest.mark.asyncio()
    async def test_chat_retries_403_by_default(self, monkeypatch):
        monkeypatch.delenv("SAGE_LLM_RETRY_STATUS_CODES", raising=False)
        monkeypatch.setenv("SAGE_LLM_RETRY_BASE_DELAY_S", "0")
        monkeypatch.setenv("SAGE_LLM_RETRY_MAX_ATTEMPTS", "3")
        client = _make_client()
        mock_http = _wire_post(
            client, [_status_error(403), _ok_post_response(_CHAT_OK)]
        )

        result = await client.chat([{"role": "user", "content": "hi"}])

        assert result.content == "ok"
        assert mock_http.post.await_count == 2

    @pytest.mark.asyncio()
    async def test_chat_context_overflow_400_not_retried_even_if_configured(
        self, monkeypatch
    ):
        monkeypatch.setenv("SAGE_LLM_RETRY_BASE_DELAY_S", "0")
        monkeypatch.setenv("SAGE_LLM_RETRY_MAX_ATTEMPTS", "3")
        monkeypatch.setenv("SAGE_LLM_RETRY_STATUS_CODES", "400")
        client = _make_client()
        mock_http = _wire_post(
            client, [_status_error(400, "maximum context length exceeded")]
        )

        with pytest.raises(LLMError) as exc_info:
            await client.chat([{"role": "user", "content": "hi"}])

        assert exc_info.value.type == LLMErrorType.CONTEXT_OVERFLOW
        assert mock_http.post.await_count == 1

    @pytest.mark.asyncio()
    async def test_chat_blocked_provider_403_not_retried(self, monkeypatch):
        monkeypatch.setenv("SAGE_LLM_RETRY_BASE_DELAY_S", "0")
        monkeypatch.setenv("SAGE_LLM_RETRY_MAX_ATTEMPTS", "3")
        monkeypatch.setenv("SAGE_LLM_RETRY_STATUS_CODES", "403")
        client = _make_client()
        mock_http = _wire_post(
            client,
            [_status_error(403, '{"detail": {"type": "blocked_provider_target"}}')],
        )

        with pytest.raises(LLMError):
            await client.chat([{"role": "user", "content": "hi"}])

        assert mock_http.post.await_count == 1


# ---------------------------------------------------------------------------
# chat_stream_events() 端到端
# ---------------------------------------------------------------------------


class TestStreamRetriesConfiguredStatusCodes:
    @pytest.mark.asyncio()
    async def test_stream_retries_configured_400_before_first_delta(self, monkeypatch):
        monkeypatch.setenv("SAGE_LLM_RETRY_BASE_DELAY_S", "0")
        monkeypatch.setenv("SAGE_LLM_RETRY_MAX_ATTEMPTS", "3")
        monkeypatch.setenv("SAGE_LLM_RETRY_STATUS_CODES", "400")
        client = _make_client()
        fail_ctx = _sse_error_ctx(400)
        ok_ctx = _sse_ctx(
            [{"choices": [{"delta": {"content": "hi"}}]}, "data: [DONE]"]
        )
        mock_http = _wire_stream(client, [fail_ctx, ok_ctx])

        events = []
        async for kind, payload in client.chat_stream_events(
            [{"role": "user", "content": "x"}]
        ):
            events.append((kind, payload))

        assert mock_http.stream.call_count == 2
        retry_events = [p for k, p in events if k == "retry"]
        assert len(retry_events) == 1
        assert "400" in retry_events[0].error_message
        assert events[-1][1].content == "hi"

    @pytest.mark.asyncio()
    async def test_stream_no_retry_on_unconfigured_400(self, monkeypatch):
        monkeypatch.setenv("SAGE_LLM_RETRY_BASE_DELAY_S", "0")
        monkeypatch.setenv("SAGE_LLM_RETRY_STATUS_CODES", "403")
        client = _make_client()
        fail_ctx = _sse_error_ctx(400)
        mock_http = _wire_stream(client, [fail_ctx])

        async def _drain() -> None:
            async for _ in client.chat_stream_events([{"role": "user", "content": "x"}]):
                pass

        with pytest.raises(LLMError) as exc_info:
            await _drain()

        assert exc_info.value.status_code == 400
        assert mock_http.stream.call_count == 1
