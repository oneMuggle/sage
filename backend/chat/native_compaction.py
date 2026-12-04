# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""M5(v6)：Provider 端原生压缩（Native Compaction，实验性）。

Sage 的 LLM 传输只走 ``/v1/chat/completions``，而 OpenAI 的
``context_management`` 参数**仅** Responses API (``/v1/responses``) 支持，
Anthropic 的 ``context_management`` **仅** Messages API (``/v1/messages``)
支持。绝大多数 OpenAI 兼容网关（Higress 等）会透传未知顶层参数，因此
本模块提供了注入入口，但**默认不启用**（``enabled=False``）。

核心设计
--------
- ``build_native_compaction_body(model_id, local_trigger)``：
  返回 ``Optional[Dict]``，键为协议方言名，值为该方言的参数片段。
  ``None`` 表示不应注入（模型未配置 / ``enabled=False`` / 已被 provider
  拒绝过）。调用方把返回值 merge 进请求 body 顶层。

- ``mark_native_compaction_rejected(model_id)``：
  当 provider 返回 unknown-parameter 错误（且错误文本提到
  ``context_management``）时调用，后续请求不再为该模型注入参数。

- ``clear_native_compaction_rejections()``：测试用，重置拒绝集。

- ``resolve_compact_threshold(config, local_trigger)``：
  把配置里的阈值换算成实际注入值。``config.compact_threshold == 0`` 时
  自动推导为 ``local_trigger - safety_margin``，确保原生压缩先于本地
  压缩触发；配置值非 0 时取两者中较小者（更保守）。

协议方言
--------
- ``"openai_responses"`` → ``{"context_management": [{"type": "compaction",
  "compact_threshold": N}]}``
- ``"anthropic_messages"`` → ``{"context_management": {"edits":
  [{"type": "clear_tool_uses_20250919", "trigger": {"type": "input_tokens",
  "value": N}}]}}`` + ``Anthropic-Beta: context-management-2025-06-27``
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Optional

from backend.model_catalog.context import (
    NativeCompactionConfig,
    native_compaction_for,
)

logger = logging.getLogger(__name__)

#: 标记 provider 拒绝 context_management 参数的错误文本特征。
#: OpenAI 返回 ``"Unknown parameter: 'context_management'"``；
#: Anthropic 返回 ``"context_management is not a valid parameter"``。
_REJECTION_PATTERNS = (
    re.compile(r"context_management", re.IGNORECASE),
    re.compile(r"unknown\s+param", re.IGNORECASE),
    re.compile(r"not\s+(?:a\s+)?valid\s+param", re.IGNORECASE),
    re.compile(r"unsupported\s+param", re.IGNORECASE),
    re.compile(r"unrecognized\s+param", re.IGNORECASE),
    re.compile(r"extra\s+inputs?\s+(?:are\s+)?not\s+permitted", re.IGNORECASE),
)

#: 进程内拒绝集：``{model_id}`` 的模型已被 provider 拒绝注入过。
_REJECTED_MODELS: set = set()


def resolve_compact_threshold(
    config: NativeCompactionConfig,
    local_trigger: int,
) -> int:
    """计算实际注入的 compact_threshold。

    Args:
        config: 模型对应的原生压缩配置。
        local_trigger: 本地压缩的触发阈值（token 数）。

    Returns:
        注入的阈值，保证 ≥ 1000（OpenAI 最小值）。
    """
    if config.compact_threshold > 0:
        candidate = min(config.compact_threshold, local_trigger - config.safety_margin)
    else:
        candidate = local_trigger - config.safety_margin
    return max(1_000, candidate)


def build_native_compaction_body(
    model_id: Optional[str],
    local_trigger: int,
) -> Optional[Dict[str, Any]]:
    """构造原生压缩的请求参数片段。

    Args:
        model_id: 当前请求的模型 id。
        local_trigger: 本地压缩触发阈值（token 数）。

    Returns:
        ``None`` 表示不应注入（模型未配置 / 已拒绝过）。否则返回字典，
        包含 ``"body"`` 键（merge 到请求 body 顶层的参数）和可选的
        ``"headers"`` 键（额外请求头）。
    """
    if not model_id or model_id in _REJECTED_MODELS:
        return None

    config = native_compaction_for(model_id)
    if config is None:
        return None

    threshold = resolve_compact_threshold(config, local_trigger)

    if config.dialect == "openai_responses":
        return {
            "body": {
                "context_management": [
                    {"type": "compaction", "compact_threshold": threshold}
                ],
            },
        }
    if config.dialect == "anthropic_messages":
        return {
            "body": {
                "context_management": {
                    "edits": [
                        {
                            "type": "clear_tool_uses_20250919",
                            "trigger": {
                                "type": "input_tokens",
                                "value": threshold,
                            },
                        }
                    ],
                },
            },
            "headers": {
                "Anthropic-Beta": "context-management-2025-06-27",
            },
        }

    logger.warning("unknown native compaction dialect: %s", config.dialect)
    return None


def is_structured_context_management_rejection(error_text: str) -> bool:
    """判断错误文本是否表示 provider 拒绝了 context_management 参数。

    匹配规则：错误文本必须同时包含 ``context_management`` 和至少一个
    "未知/无效参数" 关键词。
    """
    if not error_text:
        return False
    if not _REJECTION_PATTERNS[0].search(error_text):
        return False
    return any(p.search(error_text) for p in _REJECTION_PATTERNS[1:])


def mark_native_compaction_rejected(model_id: str) -> None:
    """标记模型已被 provider 拒绝注入 context_management 参数。"""
    if model_id:
        _REJECTED_MODELS.add(model_id)
        logger.info(
            "native compaction rejected by provider for %s; disabled for this process",
            model_id,
        )


def clear_native_compaction_rejections() -> None:
    """重置拒绝集（测试用）。"""
    _REJECTED_MODELS.clear()


__all__ = [
    "build_native_compaction_body",
    "clear_native_compaction_rejections",
    "is_structured_context_management_rejection",
    "mark_native_compaction_rejected",
    "resolve_compact_threshold",
]
