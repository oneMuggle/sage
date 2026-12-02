"""Choose a safe effective context window from resolved limits."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

from .schemas import ContextLimits

_UNKNOWN_AUTOMATIC_WINDOW = 4096

#: 默认压缩阈值（占上下文窗口的比例）
DEFAULT_COMPACT_THRESHOLD_RATIO = 0.8

#: 默认保留最近上下文比例
DEFAULT_COMPACT_RETAIN_RATIO = 0.16

#: M7: 常见模型的上下文窗口（token 数）。
#: 当 catalog 没有显式窗口配置时，用这张表替代硬编码 4096，
#: 避免 128K+ 模型被严重低估。
#: 数据来源：各 provider 官方文档（2026-11）。
MODEL_CONTEXT_WINDOWS: Dict[str, int] = {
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


# ── Per-model 压缩策略（v2） ──────────────────────────────────────────────────


@dataclass(frozen=True)
class CompactPolicy:
    """Per-model 压缩策略。

    对标 deepseek-harness compaction-basic ``ModelCompactPolicyConfig``：
    不同模型窗口大小差异大，小窗口模型更早触发压缩但保留更少原文，
    大窗口模型可以更激进地保留完整历史。

    优先级：env / settings 显式覆盖 > CompactPolicy > 硬编码默认值。
    """

    threshold_ratio: float = DEFAULT_COMPACT_THRESHOLD_RATIO
    retain_ratio: float = DEFAULT_COMPACT_RETAIN_RATIO


#: 兜底策略（模型不在下表中时使用）
DEFAULT_COMPACT_POLICY = CompactPolicy(
    threshold_ratio=DEFAULT_COMPACT_THRESHOLD_RATIO,
    retain_ratio=DEFAULT_COMPACT_RETAIN_RATIO,
)

#: Per-model 压缩策略表。
#:
#: 键为模型 id 前缀，匹配规则同 ``model_context_window``（最长前缀优先）。
#: 小窗口模型（≤32K）阈值更低 —— 留给输出的余量必须更大；
#: 大窗口模型（≥200K）阈值略高 —— 可以更充分利用上下文。
MODEL_COMPACT_POLICIES: Dict[str, CompactPolicy] = {
    # 小窗口：早压缩、少保留
    "gpt-4": CompactPolicy(threshold_ratio=0.72, retain_ratio=0.12),
    "gpt-3.5-turbo": CompactPolicy(threshold_ratio=0.75, retain_ratio=0.12),
    "llama-3": CompactPolicy(threshold_ratio=0.72, retain_ratio=0.12),
    "qwen-max": CompactPolicy(threshold_ratio=0.75, retain_ratio=0.13),
    "gemini-1.0-pro": CompactPolicy(threshold_ratio=0.75, retain_ratio=0.13),
    # 中窗口：默认
    "gpt-4o": CompactPolicy(threshold_ratio=0.80, retain_ratio=0.16),
    "gpt-4o-mini": CompactPolicy(threshold_ratio=0.78, retain_ratio=0.15),
    "gpt-4-turbo": CompactPolicy(threshold_ratio=0.80, retain_ratio=0.16),
    "deepseek-chat": CompactPolicy(threshold_ratio=0.78, retain_ratio=0.15),
    "deepseek-coder": CompactPolicy(threshold_ratio=0.80, retain_ratio=0.16),
    "deepseek-reasoner": CompactPolicy(threshold_ratio=0.78, retain_ratio=0.15),
    "qwen-plus": CompactPolicy(threshold_ratio=0.80, retain_ratio=0.16),
    # 大窗口：晚压缩、多保留
    "claude-opus-4": CompactPolicy(threshold_ratio=0.84, retain_ratio=0.20),
    "claude-sonnet-4": CompactPolicy(threshold_ratio=0.84, retain_ratio=0.20),
    "claude-haiku-4": CompactPolicy(threshold_ratio=0.82, retain_ratio=0.18),
    "claude-3-5-sonnet": CompactPolicy(threshold_ratio=0.82, retain_ratio=0.18),
    "claude-3-5-haiku": CompactPolicy(threshold_ratio=0.82, retain_ratio=0.18),
    "claude-3-opus": CompactPolicy(threshold_ratio=0.82, retain_ratio=0.18),
    "gemini-2.0-flash": CompactPolicy(threshold_ratio=0.86, retain_ratio=0.22),
    "gemini-1.5-pro": CompactPolicy(threshold_ratio=0.86, retain_ratio=0.22),
    "gemini-1.5-flash": CompactPolicy(threshold_ratio=0.86, retain_ratio=0.22),
    "o1": CompactPolicy(threshold_ratio=0.84, retain_ratio=0.20),
    "o1-pro": CompactPolicy(threshold_ratio=0.84, retain_ratio=0.20),
    "o1-mini": CompactPolicy(threshold_ratio=0.82, retain_ratio=0.18),
}


def compact_policy_for(model_id: Optional[str]) -> CompactPolicy:
    """查模型对应的压缩策略。

    匹配规则同 :func:`model_context_window`（精确 > 最长前缀）。
    未命中返回 :data:`DEFAULT_COMPACT_POLICY`。
    """
    if not model_id:
        return DEFAULT_COMPACT_POLICY
    if model_id in MODEL_COMPACT_POLICIES:
        return MODEL_COMPACT_POLICIES[model_id]
    best: CompactPolicy = DEFAULT_COMPACT_POLICY
    best_len = 0
    for key, policy in MODEL_COMPACT_POLICIES.items():
        if model_id.startswith(key) and len(key) > best_len:
            best = policy
            best_len = len(key)
    return best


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
