"""Choose a safe effective context window from resolved limits."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Dict, Optional

from .schemas import ContextLimits

logger = logging.getLogger(__name__)

#: 未命中静态窗口表时的回退值。4096 会把 128K+ 模型严重低估（压缩过早触发），
#: 故回退到保守大值；provider 的溢出信号（静默溢出检测 / overflow recovery）
#: 仍会向下纠偏真实小窗口。可用 ``SAGE_UNKNOWN_CONTEXT_WINDOW`` 覆盖。
DEFAULT_UNKNOWN_CONTEXT_WINDOW = 128_000

#: 覆盖未知模型窗口回退值的 env 键。
UNKNOWN_CONTEXT_WINDOW_ENV = "SAGE_UNKNOWN_CONTEXT_WINDOW"

#: 手动钉死窗口的合理上限（token）。超过此值视为脏数据（前端自定义输入
#: 上限同为 10M），回落 ``model_context_window``。**不**按静态表封顶
#: 「合理但偏大」的钉值——静态表是可能过期的估算，缩小用户显式配置会
#: 加速压缩（正是「不到 20% 就压缩」要修的问题）。
MAX_PLAUSIBLE_CONTEXT_WINDOW = 10_000_000

#: 默认压缩阈值（占上下文窗口的比例）
DEFAULT_COMPACT_THRESHOLD_RATIO = 0.8

#: 默认保留最近上下文比例
DEFAULT_COMPACT_RETAIN_RATIO = 0.16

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


def _unknown_automatic_window() -> int:
    """解析未知模型的窗口回退值：env 覆盖 > 默认 128K。"""
    raw = os.environ.get(UNKNOWN_CONTEXT_WINDOW_ENV, "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return DEFAULT_UNKNOWN_CONTEXT_WINDOW


def model_context_window(model_id: Optional[str]) -> int:
    """查常见模型上下文窗口映射。

    匹配规则：精确匹配 > 前缀匹配（取最长前缀）。
    未命中返回 ``DEFAULT_UNKNOWN_CONTEXT_WINDOW``（128K，可用
    ``SAGE_UNKNOWN_CONTEXT_WINDOW`` 覆盖）。
    """
    fallback = _unknown_automatic_window()
    if not model_id:
        return fallback
    if model_id in MODEL_CONTEXT_WINDOWS:
        return MODEL_CONTEXT_WINDOWS[model_id]
    best_match: int = fallback
    best_len: int = 0
    for key, window in MODEL_CONTEXT_WINDOWS.items():
        if model_id.startswith(key) and len(key) > best_len:
            best_match = window
            best_len = len(key)
    if best_len == 0:
        logger.debug(
            "未知模型 %r 无窗口映射，回退 %d tokens（SAGE_UNKNOWN_CONTEXT_WINDOW 可覆盖）",
            model_id,
            fallback,
        )
    return best_match


def sanitize_manual_window(
    value: Optional[int], model_id: Optional[str] = None
) -> Optional[int]:
    """剔除手动窗口里的脏数据。

    - 缺失 / 非法 / 非正 → ``None``（调用方按「窗口未知」处理）；
    - ``> MAX_PLAUSIBLE_CONTEXT_WINDOW`` → 视为脏数据，回落
      ``model_context_window(model_id)``（未知模型 → 128K 保守默认）；
    - 其余 → 原样返回（尊重用户显式配置）。

    背景：手动钉死的窗口会同时决定历史截断预算与 run_loop 机械压缩预算。
    一个脏值（如 128,000,000）会让所有预算线同时失效，唯一还在生效的就是
    固定阈值那条摘要压缩 —— 表现为「上下文远未用满就被压缩」。
    """
    if value is None or isinstance(value, bool) or not isinstance(value, int):
        return None
    if value <= 0:
        return None
    if value > MAX_PLAUSIBLE_CONTEXT_WINDOW:
        logger.warning(
            "手动上下文窗口 %d 超过合理上限 %d，视为脏数据并回落模型窗口",
            value,
            MAX_PLAUSIBLE_CONTEXT_WINDOW,
        )
        return model_context_window(model_id)
    return value


def effective_window(
    limits: ContextLimits, automatic: bool, fixed: int,
    model_id: Optional[str] = None,
) -> int:
    """Automatic ignores fixed; manual caps fixed by every known limit.

    M7: 当 catalog 没有显式窗口配置（``native``/``service`` 均为 None）时，
    通过 ``model_id`` 查 ``MODEL_CONTEXT_WINDOWS`` 静态映射；未命中则回退
    ``DEFAULT_UNKNOWN_CONTEXT_WINDOW``（128K），避免 128K+ 模型被硬编码
    4096 严重低估。

    手动分支在 catalog 无限额时只剔除脏数据（见
    :func:`sanitize_manual_window`），不按静态表封顶——静态表可能过期，
    缩小用户显式配置会加速压缩。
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
    if known:
        return min([fixed, *known])
    return int(sanitize_manual_window(fixed, model_id) or fixed)


# ── Provider Native Compaction (M5, 实验性) ─────────────────────────────────────


@dataclass(frozen=True)
class NativeCompactionConfig:
    """Provider 端原生压缩配置。

    部分 provider（OpenAI Responses API、Anthropic Messages API）支持在服务端
    直接压缩上下文，比客户端摘要更省 token、延迟更低。此配置控制是否对
    特定模型启用此能力。

    **默认全部 ``enabled=False``**：Sage 当前只走 ``/v1/chat/completions``，
    OpenAI 的 ``context_management`` 仅 Responses API 支持，Anthropic 需
    beta header；绝大多数代理网关不转发这两个参数，硬注入会 400。
    当用户的网关支持转发时，才把 ``enabled`` 改为 True。

    Attributes:
        enabled: 是否启用。默认 False。
        compact_threshold: 触发原生压缩的 token 阈值。0 表示按本地压缩阈值
            减去安全边距自动推导。
        safety_margin: 本地触发阈值的安全边距，确保原生压缩先于本地压缩。
        dialect: 协议方言。``"openai_responses"`` 用 OpenAI Responses API 的
            ``[{"type":"compaction",...}]`` 格式；``"anthropic_messages"``
            用 Anthropic Messages API 的 ``{"edits":[...]}`` 格式。
    """

    enabled: bool = False
    compact_threshold: int = 0
    safety_margin: int = 8_192
    dialect: str = "openai_responses"


#: 默认不开启原生压缩。需要时按模型前缀加入。
MODEL_NATIVE_COMPACTION: Dict[str, NativeCompactionConfig] = {}


def native_compaction_for(model_id: Optional[str]) -> Optional[NativeCompactionConfig]:
    """查模型对应的原生压缩配置。

    匹配规则同 ``compact_policy_for``（精确 > 最长前缀）。
    未命中返回 None。只返回 ``enabled=True`` 的配置。
    """
    if not model_id:
        return None
    if model_id in MODEL_NATIVE_COMPACTION:
        cfg = MODEL_NATIVE_COMPACTION[model_id]
        return cfg if cfg.enabled else None
    best: Optional[NativeCompactionConfig] = None
    best_len = 0
    for key, cfg in MODEL_NATIVE_COMPACTION.items():
        if model_id.startswith(key) and len(key) > best_len:
            best = cfg if cfg.enabled else None
            best_len = len(key)
    return best
