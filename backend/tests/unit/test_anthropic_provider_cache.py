"""P1-4 Anthropic prompt cache 断点单元测试。

覆盖：

- ``_build_system_prompt``：稳定前缀挂 ``cache_control``，易变段不挂；
- ``_supports_prompt_cache``：旧模型（Claude 2 / Claude 3）不支持缓存；
- ``_build_body``：**全部** system 消息都进 ``system`` 字段（回归护栏——
  旧实现只保留最后一条 system，会把基础系统提示词整段丢掉）；
- ``cache_system_prompt`` 设置项可显式覆盖模型自动判定。
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest
from sage_core import Message, Role

from backend.adapters.out.llm.anthropic_provider import (
    AnthropicProvider,
    _build_system_prompt,
    _supports_prompt_cache,
)

pytestmark = pytest.mark.unit


# ── helpers ─────────────────────────────────────────────────────────────────


def _provider() -> AnthropicProvider:
    """构造不带 httpx 客户端的 provider 实例。

    ``_build_body`` 是纯函数式组装，不碰 ``self._client``；
    绕开 ``__init__`` 可避免测试里留下未关闭的 AsyncClient。
    """
    return AnthropicProvider.__new__(AnthropicProvider)


def _msg(role: str, content: str) -> Message:
    return Message(role=Role(role), content=content)


def _build(
    messages: List[Message],
    model: str = "claude-3-5-sonnet",
    **settings: Any,
) -> Dict[str, Any]:
    return _provider()._build_body(
        model=model, messages=messages, tools=None, tool_choice=None, **settings
    )


# ── _build_system_prompt ────────────────────────────────────────────────────


class TestBuildSystemPrompt:
    def test_empty_parts_returns_empty_string(self):
        """没有任何 system 段 → 空字符串（不产出空 block 数组）。"""
        assert _build_system_prompt([]) == ""
        assert _build_system_prompt(["", None]) == ""  # type: ignore[list-item]

    def test_single_part_emits_cache_control(self):
        """单段也要用 block 数组形态，否则断点发不出去。"""
        result = _build_system_prompt(["稳定前缀"])

        assert isinstance(result, list)
        assert len(result) == 1
        assert result[0]["type"] == "text"
        assert result[0]["text"] == "稳定前缀"
        assert result[0]["cache_control"] == {"type": "ephemeral"}

    def test_only_first_part_gets_cache_control(self):
        """断点只挂第 1 段——易变段混进断点之前会让整段缓存失效。"""
        result = _build_system_prompt(["稳定前缀", "附件上下文", "记忆快照"])

        assert isinstance(result, list)
        assert len(result) == 3
        assert result[0]["cache_control"] == {"type": "ephemeral"}
        assert "cache_control" not in result[1]
        assert "cache_control" not in result[2]

    def test_cache_disabled_returns_joined_string(self):
        """关闭缓存 → 拼接字符串（旧请求体形态）。"""
        result = _build_system_prompt(["A", "B"], enable_cache=False)

        assert result == "A\n\nB"

    def test_blank_parts_are_dropped(self):
        """空段不参与拼接，也不占用「第 1 段」的位置。"""
        result = _build_system_prompt(["", "稳定前缀", ""])

        assert isinstance(result, list)
        assert len(result) == 1
        assert result[0]["text"] == "稳定前缀"
        assert result[0]["cache_control"] == {"type": "ephemeral"}


# ── _supports_prompt_cache ──────────────────────────────────────────────────


class TestSupportsPromptCache:
    @pytest.mark.parametrize(
        "model",
        [
            "claude-3-5-sonnet",
            "claude-3-5-haiku",
            "claude-3-7-sonnet",
            "claude-sonnet-4-5",
            "claude-opus-4-1",
        ],
    )
    def test_modern_models_support_cache(self, model):
        assert _supports_prompt_cache(model) is True

    @pytest.mark.parametrize(
        "model",
        [
            "claude-2",
            "claude-2.1",
            "claude-instant-1.2",
            "claude-3-opus-20240229",
            "claude-3-sonnet-20240229",
            "claude-3-haiku-20240307",
        ],
    )
    def test_legacy_models_do_not_support_cache(self, model):
        assert _supports_prompt_cache(model) is False

    def test_empty_model_is_treated_as_unsupported(self):
        """模型 id 缺失时保守关闭缓存，避免给未知端点塞 cache_control。"""
        assert _supports_prompt_cache("") is False


# ── _build_body ─────────────────────────────────────────────────────────────


class TestBuildBodySystem:
    def test_all_system_messages_are_preserved(self):
        """回归护栏：旧实现只留最后一条 system，基础提示词会被丢掉。"""
        body = _build(
            [
                _msg("system", "基础系统提示词"),
                _msg("system", "附件上下文"),
                _msg("system", "记忆快照"),
                _msg("user", "你好"),
            ]
        )

        system = body["system"]
        assert isinstance(system, list)
        assert [block["text"] for block in system] == [
            "基础系统提示词",
            "附件上下文",
            "记忆快照",
        ]

    def test_stable_prefix_carries_cache_control(self):
        """标准装配下，第 1 段（稳定）挂断点，后续易变段不挂。"""
        body = _build(
            [
                _msg("system", "基础系统提示词"),
                _msg("system", "记忆快照"),
                _msg("user", "你好"),
            ],
            model="claude-3-5-sonnet",
        )

        system = body["system"]
        assert system[0]["cache_control"] == {"type": "ephemeral"}
        assert "cache_control" not in system[1]

    def test_legacy_model_body_has_no_cache_control(self):
        """Claude 3 等旧模型走字符串形态，不带 cache_control。"""
        body = _build(
            [_msg("system", "基础系统提示词"), _msg("user", "你好")],
            model="claude-3-sonnet-20240229",
        )

        assert body["system"] == "基础系统提示词"

    def test_setting_can_disable_cache(self):
        """``cache_system_prompt=False`` → 退回字符串形态。"""
        body = _build(
            [_msg("system", "基础系统提示词"), _msg("user", "你好")],
            model="claude-3-5-sonnet",
            cache_system_prompt=False,
        )

        assert body["system"] == "基础系统提示词"

    def test_setting_can_force_enable_cache(self):
        """``cache_system_prompt=True`` → 即使模型判定不支持也挂断点。"""
        body = _build(
            [_msg("system", "基础系统提示词"), _msg("user", "你好")],
            model="claude-3-sonnet-20240229",
            cache_system_prompt=True,
        )

        system = body["system"]
        assert isinstance(system, list)
        assert system[0]["cache_control"] == {"type": "ephemeral"}

    def test_no_system_messages_omits_system_field(self):
        """没有 system 消息时不产出 ``system`` 字段（保持旧行为）。"""
        body = _build([_msg("user", "你好")])

        assert "system" not in body

    def test_non_system_messages_still_go_to_messages(self):
        """system 分离不影响其它消息进入 ``messages`` 数组。"""
        body = _build(
            [
                _msg("system", "基础系统提示词"),
                _msg("user", "你好"),
                _msg("assistant", "在的"),
            ]
        )

        assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
