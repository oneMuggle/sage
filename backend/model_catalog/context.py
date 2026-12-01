"""Choose a safe effective context window from resolved limits."""

from __future__ import annotations

<<<<<<< HEAD
from typing import Dict, Optional
=======
from typing import Optional
>>>>>>> origin/main

from .schemas import ContextLimits

_UNKNOWN_AUTOMATIC_WINDOW = 4096

#: M7: 常见模型的上下文窗口（token 数）。
#: 当 catalog 没有显式窗口配置时，用这张表替代硬编码 4096，
#: 避免 128K+ 模型被严重低估。
#: 数据来源：各 provider 官方文档（2026-11）。
<<<<<<< HEAD
MODEL_CONTEXT_WINDOWS: Dict[str, int] = {
=======
MODEL_CONTEXT_WINDOWS: dict[str, int] = {
>>>>>>> origin/main
    # OpenAI
    "gpt-4o": 128_000,
    "gpt-4o-mini": 128_000,
    "gpt-4-turbo": 128_000,
    "gpt-4": 8_192,
    "gpt-3.5-turbo": 16_385,
    "o1": 200_000,
    "o1-mini": 128_000,
    "o1-pro": 200_000,
    # Anthropic
    "claude-opus-4": 200_000,
    "claude-sonnet-4": 200_000,
    "claude-haiku-4": 200_000,
    "claude-opus-4-5": 200_000,
    "claude-sonnet-4-5": 200_000,
    "claude-3-5-sonnet": 200_000,
    "claude-3-5-haiku": 200_000,
    "claude-3-opus": 200_000,
    # Google
    "gemini-2.0-flash": 1_048_576,
    "gemini-1.5-pro": 2_097_152,
    "gemini-1.5-flash": 1_048_576,
    "gemini-1.0-pro": 32_760,
    # DeepSeek
    "deepseek-chat": 64_000,
    "deepseek-coder": 128_000,
    "deepseek-reasoner": 64_000,
    # Meta / 其他
    "llama-3": 8_192,
    "llama-3.1": 128_000,
    "llama-3.2": 128_000,
    "llama-3.3": 128_000,
    "qwen-plus": 131_072,
    "qwen-max": 32_768,
}


def model_context_window(model_id: Optional[str]) -> int:
    """查常见模型上下文窗口映射。

    匹配规则：精确匹配 > 前缀匹配（取最长前缀）。
    未命中返回 ``_UNKNOWN_AUTOMATIC_WINDOW``（4096）。
    """
    if not model_id:
        return _UNKNOWN_AUTOMATIC_WINDOW
    if model_id in MODEL_CONTEXT_WINDOWS:
        return MODEL_CONTEXT_WINDOWS[model_id]
    best_match: int = _UNKNOWN_AUTOMATIC_WINDOW
    best_len: int = 0
    for key, window in MODEL_CONTEXT_WINDOWS.items():
        if model_id.startswith(key) and len(key) > best_len:
            best_match = window
            best_len = len(key)
    return best_match


def effective_window(
    limits: ContextLimits, automatic: bool, fixed: int,
    model_id: Optional[str] = None,
) -> int:
    """Automatic ignores fixed; manual caps fixed by every known limit.

    M7: 当 catalog 没有显式窗口配置（``native``/``service`` 均为 None）时，
    通过 ``model_id`` 查 ``MODEL_CONTEXT_WINDOWS`` 静态映射，避免
    128K+ 模型被硬编码 4096 严重低估。
    """
    if not isinstance(automatic, bool):
        raise ValueError("automatic must be a boolean")
    if isinstance(fixed, bool) or not isinstance(fixed, int) or fixed <= 0:
        raise ValueError("fixed context window must be a positive integer")
    known = [value for value in (limits.native, limits.service) if value is not None]
    if automatic:
        if known:
            return min(known)
        return model_context_window(model_id)
    return min([fixed, *known])
