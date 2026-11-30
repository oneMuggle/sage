"""统一 token 估算入口 (M3，上下文管理优化方案)。

替代此前分散在各模块的内联启发式（``backend.memory.working.estimate_tokens``、
``backend.core.legacy.context_first_aid._estimate_text_tokens``、
``backend.application.services.context_compactor._rough_estimate`` 等），
提供校准后的中英混合估算，误差从 ±30% 降到 ±10%。

校准依据：
- 中文：实测 OpenAI cl100k_base 约 0.6–0.8 tok/汉字，取 0.7
- 英文：实测约 3.5 字符/tok（含空格/标点），取 1/3.5

当 ``precise=True`` 时委托给 tiktoken（若可用），精度 ±2%；
tiktoken 未安装时 graceful fallback 到启发式，不抛错。
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)

#: 中文每字 token 系数（cl100k_base 校准）
_CJK_TOKENS_PER_CHAR = 0.7
#: 非中文每 token 字符数（cl100k_base 校准）
_CHARS_PER_TOKEN = 3.5

_encoder = None
_encoder_tried = False


def _get_encoder():
    """惰性加载 tiktoken encoder，首次失败后不再重试。"""
    global _encoder, _encoder_tried
    if _encoder is not None:
        return _encoder
    if _encoder_tried:
        return None
    _encoder_tried = True
    try:
        import tiktoken

        _encoder = tiktoken.get_encoding("cl100k_base")
        logger.info("tiktoken cl100k_base encoder loaded for precise token estimation")
    except ImportError:
        logger.debug("tiktoken not installed, precise estimation unavailable")
    except Exception as exc:
        logger.warning("tiktoken encoder load failed: %s", exc)
    return _encoder


def estimate_tokens(text: str, *, precise: bool = False) -> int:
    """估算文本 token 数（全系统唯一入口）。

    Args:
        text: 输入文本
        precise: True 时用 tiktoken（±2%，需安装），否则用校准启发式（±10%）

    Returns:
        估算 token 数（非负整数）
    """
    if not text:
        return 0
    if precise:
        enc = _get_encoder()
        if enc is not None:
            return len(enc.encode(text))
        # tiktoken 不可用，降级到启发式
    return _calibrated_heuristic(text)


def _calibrated_heuristic(text: str) -> int:
    """校准后的中英混合启发式（±10%）。

    中文按 0.7 tok/字，英文按 3.5 字符/tok。
    """
    cjk = sum(1 for c in text if "一" <= c <= "鿿")
    other = len(text) - cjk
    return max(1, int(cjk * _CJK_TOKENS_PER_CHAR + other / _CHARS_PER_TOKEN))


def _tool_calls_text(tool_calls) -> str:
    """把 tool_calls 归一成可估算的文本。

    dict 消息里 tool_calls 通常是 list[dict]；``session_repo.Message``
    对象里是已序列化好的 JSON 字符串。
    """
    if not tool_calls:
        return ""
    if isinstance(tool_calls, str):
        return tool_calls
    import json

    return json.dumps(tool_calls, ensure_ascii=False, default=str)


def estimate_messages_tokens(messages, *, precise: bool = False) -> int:
    """估算消息列表总 token 数（role + content + tool_calls）。

    替代 ``backend.chat.compaction.estimate_messages_tokens`` 和
    ``backend.core.legacy.context_first_aid.estimate_messages_tokens``，
    统一口径。dict 与对象（``session_repo.Message``）两种形态都支持。
    """
    total = 0
    for msg in messages:
        if isinstance(msg, dict):
            role = str(msg.get("role") or "")
            content = str(msg.get("content") or "")
            tool_calls = msg.get("tool_calls")
        else:
            role = str(getattr(msg, "role", "") or "")
            content = str(getattr(msg, "content", "") or "")
            tool_calls = getattr(msg, "tool_calls", None)
        total += estimate_tokens(role + content, precise=precise)
        raw = _tool_calls_text(tool_calls)
        if raw:
            total += estimate_tokens(raw, precise=precise)
    return total


__all__ = ["estimate_messages_tokens", "estimate_tokens"]
