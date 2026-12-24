"""
LLM Client - 大语言模型客户端
支持 OpenAI-compatible API 协议，兼容多种提供商
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import timezone
from typing import Any, AsyncGenerator, Callable, Dict, FrozenSet, List, Optional, Tuple

import httpx

from backend.core.errors import LLMError, LLMErrorType

logger = logging.getLogger(__name__)

# 预编译：提取 LLM 输出中的 <think>...</think> 推理块。
# 部分 provider（如 DeepSeek）把推理内容用此标签包裹在 content 字段中。
THINK_TAG_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL)

#: 本机 LLM 代理请求携带的单次请求超时预算头（秒）。
#: 代理（backend/api/llm_proxy_routes.py）据此把上游读超时对齐到本次请求的预算
#: （另加宽限），避免代理内置超时（llmProxyTimeoutS，默认 60s）早于调用方超时
#: 切断流式响应 —— 那会把本应可重试的 TIMEOUT 变成调用方眼中的 chunked 流中断
#: （``RemoteProtocolError: ... incomplete chunked read``）。2026-12-24。
LLM_REQUEST_TIMEOUT_HEADER = "X-Sage-LLM-Timeout-S"

# ===== L3 请求层重试退避（对标增强第二轮批次 B）=====
# 2026-11-03: 默认值统一从 ``backend.core.retry_defaults.RETRY_DEFAULTS`` 读取。
# 以下 4 个别名保留供测试 monkeypatch 使用（如 ``_LLM_RETRY_MAX_DELAY_S = 0.01``）。
from backend.core.retry_defaults import RETRY_DEFAULTS, resolve_retry_settings

#: 默认最大尝试次数（首次 + 4 次重试）；env ``SAGE_LLM_RETRY_MAX_ATTEMPTS`` 覆盖
_LLM_RETRY_MAX_ATTEMPTS = RETRY_DEFAULTS["llmRetryMaxAttempts"]
#: 指数退避基数秒数；env ``SAGE_LLM_RETRY_BASE_DELAY_S`` 覆盖
_LLM_RETRY_BASE_DELAY_S = RETRY_DEFAULTS["llmRetryBaseDelayS"]
#: 单次退避上限
_LLM_RETRY_MAX_DELAY_S = RETRY_DEFAULTS["llmRetryMaxDelayS"]
#: 自动重试的总时长预算（秒）：从首次尝试起算，含在途请求与退避的累计耗时。
#: 0 表示不限制；env ``SAGE_LLM_RETRY_TOTAL_BUDGET_S`` 覆盖（调试/测试用）。
_LLM_RETRY_TOTAL_BUDGET_S = RETRY_DEFAULTS["llmRetryTotalBudgetS"]
#: 预算启用时，剩余预算低于该值就不再发起新的尝试（避免"必然超时"的空等）。
_LLM_RETRY_MIN_ATTEMPT_S = 5.0
#: 可重试的错误类型：限流 / 服务端错误 / 超时 / 网络不可达
_RETRYABLE_ERROR_TYPES = frozenset(
    {
        LLMErrorType.RATE_LIMITED,
        LLMErrorType.SERVER_ERROR,
        LLMErrorType.TIMEOUT,
        LLMErrorType.NETWORK,
    }
)


def _is_retryable_error(llm_err: LLMError, retry_status_codes: FrozenSet[int]) -> bool:
    """该错误是否可走自动重试（2026-12-22 扩展）。

    - 内置可重试类型（429 / 5xx / 超时 / 网络）始终可重试、不可配置关闭；
    - 其余错误仅在「分类为通用 UNKNOWN、状态码命中用户配置的额外状态码
      集合（``llmRetryStatusCodes``）、且未被标记 ``non_retryable``」时可重试。
      上下文溢出（CONTEXT_OVERFLOW）、认证失败（AUTH_FAILED）、模型不支持
      图片输入与代理安全拦截因此天然被排除。
    """
    if llm_err.type in _RETRYABLE_ERROR_TYPES:
        return True
    return (
        llm_err.type == LLMErrorType.UNKNOWN
        and llm_err.status_code in retry_status_codes
        and not llm_err.non_retryable
    )

#: 上下文溢出的响应体特征串（小写匹配）。覆盖主流 provider 的措辞：
#: OpenAI "maximum context length"、Anthropic "prompt is too long"、
#: Gemini "input token count exceeds"、DeepSeek "maximum context length" 等。
_CONTEXT_OVERFLOW_MARKERS = (
    "context length",
    "maximum context",
    "context_length",
    "context window",
    "prompt is too long",
    "input token count",
    "too many tokens",
    "exceeds the maximum",
    "reduce the length",
    "input length exceeds",
    # v7 P0-5: 扩展特征串（对标 pi/openclaw 的 payload-too-large 检测）
    "request too large",
    "request_too_large",
    "payload too large",
    "payload_too_large",
    "request entity too large",
    "input is too large",
    "content too large",
    # LLM 代理(llm_proxy_routes)对上游 4xx 做脱敏后只保留结构化的
    # detail.type;命中溢出特征串时代理把它标为 "context_overflow"。
    # 这里认得该标记, 走代理的链路才能触发溢出急救压缩。
    "context_overflow",
)


def _is_context_overflow_text(text: str) -> bool:
    """判断错误文本是否命中上下文溢出特征串（大小写不敏感）。"""
    lowered = text.lower()
    return any(marker in lowered for marker in _CONTEXT_OVERFLOW_MARKERS)


# 4xx 响应体命中这些特征串 → 上游拒绝图片输入（模型不支持 vision）。
# 这不是可重试错误，但需要把用户从「LLM HTTP 错误: 400」引向恢复路径。
_IMAGE_UNSUPPORTED_MARKERS = (
    "image_url",
    "image input",
    "does not support image",
    "doesn't support image",
    "image is not supported",
    "unsupported image",
    "vision is not supported",
    "not support vision",
    "unknown variant `image",
)


def _is_image_unsupported_text(text: str) -> bool:
    """判断错误文本是否命中「模型不支持图片输入」特征串（大小写不敏感）。"""
    lowered = text.lower()
    return any(marker in lowered for marker in _IMAGE_UNSUPPORTED_MARKERS)


#: LLM 代理安全拦截（blocked_provider_target）的特征串 — 403 属配置/安全问题，
#: 即使「额外重试状态码」勾选 403 也不应重试（2026-12-22）。
_BLOCKED_PROVIDER_MARKER = "blocked_provider_target"


def _detect_native_compaction_rejection(
    exc: Exception, body_text: str, model_id: str = "",
) -> None:
    """M5(v6)：检测 provider 拒绝 context_management 参数并标记模型。

    优先使用调用方传入的 ``model_id``；若未提供，则从 httpx 异常的请求
    body 中提取 model 字段。若错误文本命中 native compaction rejection
    模式，则标记该模型，后续请求跳过注入。
    任何解析失败静默忽略（旁路检测，不影响主错误处理）。
    """
    try:
        from backend.chat.native_compaction import (
            is_structured_context_management_rejection,
            mark_native_compaction_rejected,
        )
    except ImportError:
        return
    if not is_structured_context_management_rejection(body_text):
        return
    model = model_id
    if not model:
        try:
            import json as _json

            request = getattr(getattr(exc, "response", None), "request", None)
            raw_body = getattr(request, "content", None)
            if raw_body:
                parsed = _json.loads(raw_body)
                model = parsed.get("model", "")
        except Exception:  # noqa: BLE001
            return
    if model:
        mark_native_compaction_rejected(model)


def _retry_settings() -> Tuple[int, float, float, float, FrozenSet[int]]:
    """读重试配置：委托给 ``resolve_retry_settings()``，env > app_settings > 默认。

    任何解析失败回退默认（由 ``resolve_retry_settings`` 内部处理），永不抛错。
    返回:
        (max_attempts, base_delay, max_delay, total_budget, retry_status_codes) 元组
        retry_status_codes 为额外可重试 HTTP 状态码集合（2026-12-22）

    兼容性:
        测试 monkeypatch ``_LLM_RETRY_MAX_DELAY_S`` 等别名时，这些别名作为
        ``defaults`` 传入，覆盖 ``RETRY_DEFAULTS`` 模块级常量。
    """
    # 读 app_settings（可以是 camelCase 或 snake_case，resolve_retry_settings 会归一）
    raw_app_settings: Dict[str, Any] = {}
    try:
        from backend.data.settings_repo import SettingsRepository
        raw = SettingsRepository().get_json("app_settings") or {}
        if isinstance(raw, dict):
            raw_app_settings = raw
    except (ImportError, OSError, ValueError, TypeError):
        pass  # 读配置失败回退 env/默认

    # 用模块别名作为 defaults（测试 monkeypatch 会覆盖这些别名）
    defaults = {
        "llmRetryMaxAttempts": _LLM_RETRY_MAX_ATTEMPTS,
        "llmRetryBaseDelayS": _LLM_RETRY_BASE_DELAY_S,
        "llmRetryMaxDelayS": _LLM_RETRY_MAX_DELAY_S,
        "llmRetryTotalBudgetS": _LLM_RETRY_TOTAL_BUDGET_S,
    }

    settings = resolve_retry_settings(raw_app_settings, defaults=defaults)
    return (
        settings.max_attempts,
        settings.base_delay_s,
        settings.max_delay_s,
        settings.total_budget_s,
        settings.retry_status_codes,
    )


def _retry_now() -> float:
    """单调时钟（独立函数以便测试 monkeypatch 预算判定）。"""
    return time.monotonic()


def _retry_backoff_seconds(err: LLMError, attempt: int, base_delay: float, max_delay: float) -> float:
    """第 attempt 次失败后的退避秒数：retry-after 优先,否则指数退避封顶。"""
    if err.retry_after:
        return min(float(err.retry_after), max_delay)
    return min(base_delay * (2 ** (attempt - 1)), max_delay)


@dataclass
class RetryEvent:
    """LLM 请求重试事件（2026-10-13）。

    当 LLM 请求失败触发重试时，通过回调推送此事件到前端，让用户感知重试状态。

    Attributes:
        attempt: 刚失败的尝试序号（从 1 开始）
        max_attempts: 最大尝试次数（含首次请求）
        error_type: 错误类型（timeout/network_error/server_error/rate_limited）
        error_message: 错误消息
        delay: 本次重试前的等待时间（秒）
        elapsed_s: 自本轮请求首次尝试起累计耗时（含此前在途 + 退避）
        attempt_timeout_s: 下一次尝试的单次请求超时上限（秒）；无预算时 None
        budget_total_s: 自动重试总时长预算（秒）；未配置/0 = 不限时为 None
        budget_remaining_s: 本次等待之后剩余的预算（秒）；无预算时为 None
    """
    attempt: int
    max_attempts: int
    error_type: str  # LLMErrorType.value
    error_message: str
    delay: float
    elapsed_s: float = 0.0
    attempt_timeout_s: Optional[float] = None
    budget_total_s: Optional[float] = None
    budget_remaining_s: Optional[float] = None


@dataclass
class RetryAttemptStartedEvent:
    """重试请求已发出（退避结束、进入在途等待）事件（2026-11-03）。

    与 RetryEvent（失败后、退避前）配对，让前端区分"退避倒计时"与
    "请求在途、等待上游首字节"两个阶段，避免横幅在 60s 静默期内静止不动。
    """
    attempt: int                      # 即将/正在进行的尝试序号（失败次数 + 1）
    elapsed_s: float                  # 自本轮首次尝试起累计耗时（含退避）
    attempt_timeout_s: Optional[float] = None
    budget_remaining_s: Optional[float] = None


@dataclass(frozen=True)
class EndpointHop:
    """2026-11-26: 故障转移链中的一跳（一个端点的请求参数快照）。

    由 ``llm_factory.build_endpoint_chain`` 按优先级构建，注入
    ``LLMConfig.endpoint_chain``。无链时 LLMClient 按 config 构造单跳，
    行为与历史完全一致。
    """

    endpoint_id: Optional[str] = None
    endpoint_name: Optional[str] = None
    base_url: str = ""
    api_key: str = ""
    provider: str = "openai"
    model: str = ""
    fallback_model: Optional[str] = None
    reasoning_effort: Optional[str] = None
    thinking_budget: Optional[int] = None


@dataclass
class FailoverEvent:
    """2026-11-26: 端点故障转移事件（reason = 触发的 LLMErrorType.value）。"""

    from_endpoint: Optional[str]
    from_endpoint_name: Optional[str]
    to_endpoint: Optional[str]
    to_endpoint_name: Optional[str]
    reason: str
    hop_index: int
    total_hops: int


def _retry_budget_exhausted_error(
    llm_err: LLMError,
    attempt: int,
    max_attempts: int,
    delay: float,
    total_budget: float,
) -> LLMError:
    """预算耗尽时抛出的错误：保留原始类型/状态码，并给出可操作提示。"""
    if delay > 0:
        reason = (
            f"本次重试还需等待 {delay:.0f}s，加上此前累计等待将超过 "
            f"{total_budget:.0f}s 总时长预算。"
        )
    else:
        reason = f"剩余预算已不足以完成一次新的尝试（总时长预算 {total_budget:.0f}s）。"
    return LLMError(
        llm_err.type,
        f"{llm_err.message}（已尝试 {attempt}/{max_attempts} 次后停止：{reason}"
        f"可在「设置 → 基础 → LLM 重试」调大总时长预算或降低最大退避）",
        status_code=llm_err.status_code,
        retry_after=llm_err.retry_after,
    )


def extract_cached_tokens(usage: Dict[str, Any]) -> int:
    """多 provider 缓存命中字段归一化（L4 缓存感知记账）。

    全链路走 OpenAI 兼容线格式,缓存命中字段各家不同:
    - OpenAI 系: ``usage.prompt_tokens_details.cached_tokens``
    - DeepSeek: ``usage.prompt_cache_hit_tokens``
    - Anthropic 原生形态（经兼容网关透传时）: ``usage.cache_read_input_tokens``

    注意: prompt_tokens 已**包含**命中部分（OpenAI/DeepSeek 口径）,
    调用方拆账时用 prompt - cached 计全价输入。
    """
    if not isinstance(usage, dict):
        return 0
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        try:
            return int(details.get("cached_tokens") or 0)
        except (TypeError, ValueError):
            return 0
    for key in ("prompt_cache_hit_tokens", "cache_read_input_tokens"):
        value = usage.get(key)
        if value:
            try:
                return int(value)
            except (TypeError, ValueError):
                continue
    return 0


def extract_cache_write_tokens(usage: Dict[str, Any]) -> int:
    """多 provider **写入缓存** token 归一化（P2-G 成本保真）。

    与 :func:`extract_cached_tokens`（读命中）配对：
    - OpenAI 系扩展: ``usage.prompt_tokens_details.cache_write_tokens``
    - Anthropic 原生形态: ``usage.cache_creation_input_tokens``
    - 部分网关: 顶层 ``cache_write_tokens``
    - Anthropic 分档形态: ``usage.cache_creation.ephemeral_5m_input_tokens``
      + ``ephemeral_1h_input_tokens``（求和）

    写 token 在本仓库的 OpenAI 兼容口径下**包含在 prompt_tokens 内**，
    计价侧（``estimate_cost_usd``）会把它从全价输入中拆出、按 1.25×
    写溢价计。任何解析失败返回 0（fail-open）。
    """
    if not isinstance(usage, dict):
        return 0
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        try:
            value = int(details.get("cache_write_tokens") or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
    for key in ("cache_creation_input_tokens", "cache_write_tokens"):
        try:
            value = int(usage.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    creation = usage.get("cache_creation")
    if isinstance(creation, dict):
        total = 0
        for key in ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens"):
            try:
                total += int(creation.get(key) or 0)
            except (TypeError, ValueError):
                continue
        return max(0, total)
    return 0


@dataclass
class LLMMessage:
    """单条对话消息"""

    role: str  # "system" | "user" | "assistant" | "tool"
    content: str
    tool_calls: Optional[List[Dict[str, Any]]] = None
    tool_call_id: Optional[str] = None


@dataclass
class LLMToolCall:
    """工具调用"""

    id: str
    name: str
    arguments: str  # JSON string


@dataclass
class LLMChoice:
    """单条回复选项"""

    message: LLMMessage
    finish_reason: Optional[str] = None
    tool_calls: Optional[List[LLMToolCall]] = None


@dataclass
class LLMResponse:
    """LLM 回复"""

    content: str = ""
    reasoning_content: Optional[str] = (
        None  # LLM 思考/推理过程（Claude extended thinking, o1 reasoning 等）
    )
    model: str = ""
    finish_reason: Optional[str] = None
    tool_calls: List[LLMToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    # M6 生态扩展: OpenAI 响应中的原始 usage 块 (prompt_tokens /
    # completion_tokens / total_tokens)。响应无 usage 字段时保持 None —
    # 既有调用方不受影响。
    usage: Optional[Dict[str, int]] = None
    raw: Optional[Dict[str, Any]] = None
    # 第二轮 C1 (对话阅读体验): 本次调用的首字延迟 / 总耗时（毫秒）。流式请求
    # 两者都有；非流式只有 latency_ms；拿不到时为 None。
    first_token_ms: Optional[int] = None
    latency_ms: Optional[int] = None


@dataclass
class LLMConfig:
    """LLM 连接配置"""
    provider: str = "openai"  # openai, claude, gemini, deepseek, ollama, custom
    api_key: str = ""
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-3.5-turbo"
    temperature: float = 0.7
    max_tokens: int = 4096
    timeout: int = 60
    # 推理参数（覆盖 commit #38 之前的硬编码 "custom" provider 路径，
    # 让用户在前端选的真实 provider 透传到 LLMClient，并启用 thinking 输出）
    reasoning_effort: Optional[str] = None  # OpenAI o1/o3/5: "low" | "medium" | "high"
    thinking_budget: Optional[int] = None  # Gemini 2.5: 思考 token 上限,0 关闭,-1 动态
    extra_headers: Dict[str, str] = field(default_factory=dict)
    # === v2: LLM proxy 路由 ===
    # 为统一「测试连接」与「chat」两条路径的 baseUrl 解析规则（避免 baseUrl 是否
    # 包含 `/v1` 后缀的二义性），所有 LLM HTTP 调用现在走本机 FastAPI 上的
    # `/api/v1/llm/*` 反向代理。`base_url` 仍然是用户填的真实上游 URL（用于
    # 构造 `X-LLM-Provider-Url` header），`backend_url` 是本机后端地址（默认
    # 从环境变量 `BACKEND_URL` 读取，否则 `http://127.0.0.1:8765`）。
    # 当 `use_proxy=False` 时，绕过 proxy 直连上游 — 仅用于单测（respx mock
    # 直接拦截上游调用，简化 fixture）。
    backend_url: str = field(
        default_factory=lambda: os.environ.get("BACKEND_URL", "http://127.0.0.1:8765")
    )
    use_proxy: bool = True
    # D-1 (round5 批次 D): 主模型重试耗尽后的同 endpoint 降级模型
    # （如 gpt-4o → gpt-4o-mini）。None = 不降级。仅对可重试类错误
    # （限流/服务端错误/超时/网络）生效,每实例至多降级一次。
    fallback_model: Optional[str] = None
    # Task 5 (2026-09-15): endpoint identity for usage attribution
    endpoint_id: Optional[str] = None
    # 模型目录解析出的实际上下文窗口（token）。run_loop 用它派生上下文
    # 高水位预算——见 context_first_aid.effective_budget_tokens。None =
    # 未解析到，按默认常量兜底，不会关闭压缩。
    context_window: Optional[int] = None
    # 2026-11-26: 优先级故障转移链。空 = 单端点（历史行为）。
    endpoint_chain: List[EndpointHop] = field(default_factory=list)

    def compute_dynamic_timeout(self, messages: List[Dict[str, Any]]) -> int:
        """根据模型和上下文长度计算动态超时。

        公式：
        - base_timeout = 60 秒
        - context_factor = estimated_tokens / 1000（每 1000 tokens 增加 1 倍）
        - model_factor = 2.0（GPT-4/o1/o3/DeepSeek R1）或 1.0（其他）
        - timeout = min(base_timeout * (1 + context_factor) * model_factor, max_timeout)

        Args:
            messages: 消息列表（已转换格式，包含 role/content）

        Returns:
            动态超时时间（秒），上限为 llmTotalTimeoutS 或 300 秒
        """
        # 导入 token 估算函数
        try:
            from backend.chat.compaction import estimate_messages_tokens
        except ImportError:
            logger.warning("estimate_messages_tokens 导入失败，回退默认超时")
            return self.timeout

        # 估算 token 数
        try:
            estimated_tokens = estimate_messages_tokens(messages)
        except Exception:
            logger.warning("token 估算失败，回退默认超时", exc_info=True)
            return self.timeout

        # 计算 context_factor：每 1000 tokens 增加 1 倍
        context_factor = estimated_tokens / 1000.0

        # 计算 model_factor：慢模型（GPT-4/o1/o3/DeepSeek R1）×2
        model_lower = self.model.lower()
        is_slow_model = any(
            marker in model_lower
            for marker in ("gpt-4", "o1", "o3", "deepseek-r1", "claude-3")
        )
        model_factor = 2.0 if is_slow_model else 1.0

        # 计算动态超时
        base_timeout = 60
        computed_timeout = base_timeout * (1.0 + context_factor) * model_factor

        # 读取用户配置的最大超时（llmTotalTimeoutS），默认 300 秒
        max_timeout = 300
        try:
            from backend.data.settings_repo import SettingsRepository
            raw = SettingsRepository().get_json("app_settings") or {}
            if isinstance(raw, dict):
                user_max = raw.get("llmTotalTimeoutS")
                if isinstance(user_max, (int, float)) and user_max > 0:  # noqa: UP038
                    max_timeout = int(user_max)
        except Exception:
            logger.warning("读取 llmTotalTimeoutS 失败，使用默认上限 300s", exc_info=True)

        # 截断到上限
        final_timeout = min(int(computed_timeout), max_timeout)

        logger.info(
            "动态超时: model=%s tokens=%d context_factor=%.2f model_factor=%.1f timeout=%ds",
            self.model,
            estimated_tokens,
            context_factor,
            model_factor,
            final_timeout,
        )

        return final_timeout


def _capture_price_snapshot(
    endpoint_id: Optional[str], model_id: Optional[str]
) -> Optional[Any]:
    """Task 5: Capture immutable pricing snapshot from model catalog.

    Returns PriceSnapshot if catalog has pricing for the endpoint+model,
    else None (fail-open: usage tracking falls back to hardcoded pricing).
    """
    if not endpoint_id or not model_id:
        return None
    try:
        from datetime import datetime

        from backend.data.database import get_database
        from backend.model_catalog.repository import CatalogRepository
        from backend.model_catalog.schemas import EndpointKey
        from backend.services.usage_tracker import PriceSnapshot

        repo = CatalogRepository(get_database())
        resolved = repo.resolve(EndpointKey(endpoint_id=endpoint_id, model_id=model_id))
        price = resolved.price
        # Only create snapshot if we have at least one price
        if price.input_per_million is None and price.output_per_million is None:
            return None
        return PriceSnapshot(
            input_per_million=str(price.input_per_million) if price.input_per_million is not None else None,
            output_per_million=str(price.output_per_million) if price.output_per_million is not None else None,
            scope=getattr(price, "currency", "USD") or "USD",
            revision=0,  # TODO: wire revision from catalog layers
            source="catalog",
            currency=getattr(price, "currency", "USD") or "USD",
            method="basic_io",
            computed_at=datetime.now(timezone.utc).isoformat(),  # noqa: UP017 — datetime.UTC 是 Py 3.11+, sage-backend 跑 3.10
        )
    except Exception:
        return None  # fail-open: catalog unavailable


class StreamToolCallAggregator:
    """把流式响应中的 tool_calls 增量按 index 聚合成完整调用（L2 真流式）。

    OpenAI 兼容流式协议里,一次工具调用拆成多个 delta:
    ``{"index": 0, "id": "call_x", "function": {"name": "f", "arguments": "{\"a\"}}``
    ``{"index": 0, "function": {"arguments": ": 1}"}}``
    arguments 字符串逐段拼接,id/name 只在首块出现。部分上游省略 index ——
    按 0 处理（单调用场景唯一合理默认）。
    """

    def __init__(self) -> None:
        # index -> {"id": str, "name": str, "arguments": str}
        self._partials: Dict[int, Dict[str, str]] = {}

    def feed(self, delta_tool_calls: Any) -> List[Dict[str, Any]]:
        """消费一个 chunk 的 ``delta.tool_calls``（list 或 None），非法形状静默跳过。

        P2-O 工具参数流式化：返回本次消费出的增量事件列表（供上层实时下发
        ``tool_call_delta``）——每项::

            {"index": int, "id": str, "name": str, "arguments_delta": str}

        id/name 为槽位当前已知值（首块后补全）；``arguments_delta`` 为本块新增的
        参数片段。无任何增量（非法形状 / 空 chunk）→ 空列表。
        """
        events: List[Dict[str, Any]] = []
        if not isinstance(delta_tool_calls, list):
            return events
        for delta in delta_tool_calls:
            if not isinstance(delta, dict):
                continue
            index = delta.get("index")
            if isinstance(index, bool) or not isinstance(index, int):
                index = 0
            slot = self._partials.setdefault(index, {"id": "", "name": "", "arguments": ""})
            id_before, name_before = slot["id"], slot["name"]
            if isinstance(delta.get("id"), str) and delta["id"] and not slot["id"]:
                slot["id"] = delta["id"]
            arguments_piece = ""
            function = delta.get("function")
            if isinstance(function, dict):
                if isinstance(function.get("name"), str) and function["name"] and not slot["name"]:
                    slot["name"] = function["name"]
                piece = function.get("arguments")
                if isinstance(piece, str):
                    arguments_piece = piece
                    slot["arguments"] += piece
            if (
                not arguments_piece
                and slot["id"] == id_before
                and slot["name"] == name_before
            ):
                continue
            events.append(
                {
                    "index": index,
                    "id": slot["id"],
                    "name": slot["name"],
                    "arguments_delta": arguments_piece,
                }
            )
        return events

    def build(self) -> List[LLMToolCall]:
        """按 index 升序输出聚合结果；name 为空的残缺调用丢弃。"""
        calls: List[LLMToolCall] = []
        for index in sorted(self._partials):
            slot = self._partials[index]
            if not slot["name"]:
                continue
            calls.append(
                LLMToolCall(
                    id=slot["id"] or f"call_{index}",
                    name=slot["name"],
                    arguments=slot["arguments"] or "{}",
                )
            )
        return calls


class LLMClient:
    """
    LLM 客户端，支持 OpenAI-compatible API

    用法:
        config = LLMConfig(
            provider="openai",
            api_key="sk-xxx",
            model="gpt-4"
        )
        client = LLMClient(config)
        response = await client.chat(messages)
    """

    def __init__(self, config: LLMConfig):
        self.config = config
        self._client: Optional[httpx.AsyncClient] = None
        # 2026-11-26: 非主跳的 HTTP 客户端缓存（按 endpoint_id/base_url 键）。
        self._hop_clients: Dict[str, httpx.AsyncClient] = {}
        # L2 真流式 (2026-09-06): 流式 + tools 首块前失败过的 provider 标记
        # （部分上游不支持 stream+tools 或 stream_options）。置位后
        # run_loop 直接走非流式,避免每次迭代都白白多打一个失败请求。
        self.stream_unsupported = False
        # L8 (批次 C): 用量归因的会话维度——run_loop 按需注入,缺省 None
        # (usage_events 落库为 unattributed 行)。
        self.session_id: Optional[str] = None

    def _get_client(self) -> httpx.AsyncClient:
        """获取或创建 HTTP 客户端

        v2: 默认走本机 LLM proxy (`<backend_url>/api/v1/llm`),把真实上游 URL
        通过 `X-LLM-Provider-Url` header 注入,与前端"测试连接"走同一通路。
        单测场景下 `LLMConfig(use_proxy=False)` 切回直连上游,保持 fixture 简洁。
        """
        if self._client is None or self._client.is_closed:
            headers: Dict[str, str] = {"Content-Type": "application/json"}

            if self.config.use_proxy:
                backend = (self.config.backend_url or "http://127.0.0.1:8765").rstrip("/")
                client_base_url = f"{backend}/api/v1/llm"
                headers["X-LLM-Provider-Url"] = self.config.base_url
            else:
                # r69: 直连去重 —— 请求路径固定 /v1/chat/completions，base_url
                # 带 /v1 后缀时剥掉，否则 httpx 合并出 /v1/v1/… 404（与代理
                # _join_provider_url 同口径）。
                client_base_url = self.config.base_url.rstrip("/")
                if client_base_url.endswith("/v1"):
                    client_base_url = client_base_url[: -len("/v1")]

            if self.config.api_key:
                headers["Authorization"] = f"Bearer {self.config.api_key}"
            headers.update(self.config.extra_headers)

            # The proxy's process-local capability is distinct from the
            # provider API key. Read only the explicitly injected token: the
            # local-auth helper's generated fallback is not available to an
            # independently authenticated HTTP request. Omitting this header
            # when the token is absent preserves the proxy's fail-closed 401.
            if self.config.use_proxy:
                local_auth_token = os.environ.get("SAGE_LOCAL_AUTH_TOKEN")
                if local_auth_token:
                    headers["X-Sage-Local-Authorization"] = f"Bearer {local_auth_token}"

            self._client = httpx.AsyncClient(
                base_url=client_base_url,
                headers=headers,
                timeout=httpx.Timeout(self.config.timeout),
            )
        return self._client

    def _proxy_timeout_headers(self, timeout_s: float) -> Dict[str, str]:
        """代理模式下携带本次请求的超时预算头。

        代理（``/api/v1/llm/*``）据此把上游读超时对齐到本次请求的预算，
        不再用更短的内置超时（默认 60s）提前切断流式响应。
        ``use_proxy=False``（单测直连上游）不发送。
        """
        if not self.config.use_proxy:
            return {}
        seconds = max(1.0, float(timeout_s))
        return {LLM_REQUEST_TIMEOUT_HEADER: f"{seconds:.1f}"}

    async def close(self):
        """关闭 HTTP 客户端"""
        if self._client and not self._client.is_closed:
            await self._client.aclose()
        for client in self._hop_clients.values():
            if not client.is_closed:
                await client.aclose()
        self._hop_clients.clear()

    @staticmethod
    def _raise_classified_error(exc: Exception, model_id: str = "") -> None:
        """把底层异常映射为分类的 ``LLMError`` 并抛出。

        ``chat`` 与 ``chat_stream`` 共享同一套分类规则
        （见 ``backend.core.errors.LLMErrorType``）:

        - ``httpx.TimeoutException``                      → TIMEOUT
        - ``httpx.ConnectError``                          → NETWORK（连接建立失败）
        - ``httpx.RemoteProtocolError`` / ``ReadError`` / ``WriteError``
                                                          → NETWORK（流传输中断：
                                                            chunked body 不完整 /
                                                            读写出错）
        - ``httpx.HTTPStatusError``                       → AUTH_FAILED (401)
                                                          / RATE_LIMITED (429)
                                                          / SERVER_ERROR (5xx)
                                                          / CONTEXT_OVERFLOW (400/413
                                                            且命中溢出特征串)
                                                          / UNKNOWN (其余；状态码
                                                            命中 llmRetryStatusCodes
                                                            时可重试，见
                                                            ``_is_retryable_error``)
        - ``ValueError`` / ``KeyError``                   → PARSING（``json.JSONDecodeError``
                                                            是 ValueError 子类）
        - 其余异常                                        → UNKNOWN

        本方法总是抛出异常，不会正常返回。
        """
        if isinstance(exc, httpx.TimeoutException):
            logger.error(f"LLM 请求超时: {exc}")
            raise LLMError(LLMErrorType.TIMEOUT, f"请求 LLM 超时: {exc}")
        if isinstance(exc, httpx.ConnectError):
            logger.error(f"LLM 连接失败: {exc}")
            raise LLMError(LLMErrorType.NETWORK, f"无法连接 LLM: {exc}")
        # 流传输中断（chunked body 不完整 / 读写出错）→ 归为网络层失败，触发重试。
        # 与 backend/tools/http_factory.py 的 RETRYABLE_EXCEPTIONS 口径一致。
        # httpx 0.26 MRO：RemoteProtocolError/ReadError/WriteError 都是 TransportError
        # 子类，但不是 ConnectError 子类，因此必须单列分支（不会落入上条 ConnectError）。
        if isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)):  # noqa: UP038
            logger.error(f"LLM 流传输中断: {exc}")
            raise LLMError(
                LLMErrorType.NETWORK,
                f"LLM 连接中断: {exc}"
                "（流式响应被对端提前关闭；若反复出现，多为上游或网关长时间无输出被断开，"
                "可稍后重试、更换端点/网络，或检查上游网关的读超时配置）",
            )
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            if status == 401:
                raise LLMError(LLMErrorType.AUTH_FAILED, "API Key 无效或过期", status_code=401)
            if status == 429:
                retry_after = None
                try:
                    retry_after = int(exc.response.headers.get("retry-after", "0")) or None
                except (ValueError, TypeError):
                    retry_after = None
                raise LLMError(
                    LLMErrorType.RATE_LIMITED,
                    "请求过于频繁，请稍后再试",
                    status_code=429,
                    retry_after=retry_after,
                )
            if 500 <= status < 600:
                # Sage 自己的 LLM 代理在等待上游超时时回 504，并在 detail.type
                # 标注 upstream_timeout。识别它 → 给出可操作提示（代理超时可配）。
                body_text = ""
                try:
                    body_text = exc.response.text or ""
                except Exception:  # noqa: BLE001 — 流式/未读取响应体，按空处理
                    body_text = ""
                if status == 504 and "upstream_timeout" in body_text:
                    raise LLMError(
                        LLMErrorType.TIMEOUT,
                        "LLM 代理超时：上游长时间未返回任何数据。"
                        "可在「设置 → 基础 → LLM 代理超时」中调大超时时间，"
                        "或检查上游服务与网络。",
                        status_code=504,
                    )
                raise LLMError(
                    LLMErrorType.SERVER_ERROR, f"LLM 服务端错误 (HTTP {status})", status_code=status
                )
            # RT1 (round7): HTTP 400/413 且响应体命中溢出特征串 → CONTEXT_OVERFLOW。
            # 不命中特征串的 4xx 维持 UNKNOWN（避免把真实参数错误误标成溢出）。
            if status in (400, 413, 422):
                body_text = ""
                try:
                    body_text = exc.response.text or ""
                except Exception:  # noqa: BLE001 — 流式/已关闭响应读不出正文，按空处理
                    body_text = ""
                error_text = f"{exc} {body_text}"
                if _is_context_overflow_text(error_text):
                    raise LLMError(
                        LLMErrorType.CONTEXT_OVERFLOW,
                        f"输入超过模型上下文窗口 (HTTP {status})",
                        status_code=status,
                    )
                if _is_image_unsupported_text(error_text):
                    raise LLMError(
                        LLMErrorType.UNKNOWN,
                        "该模型可能不支持图片输入。请更换支持视觉的对话模型，"
                        "或在「设置 → 模型 → 视觉能力」中标记为“不支持图片”，"
                        "以启用视觉理解模型或本地 OCR 回退。",
                        status_code=status,
                        # 2026-12-22: 重试必然同样失败；即使勾选 400/422 也不重试。
                        non_retryable=True,
                    )
                # M5(v6)：检测 provider 拒绝 context_management 参数。
                # 命中时标记该模型，后续请求不再注入原生压缩参数。
                _detect_native_compaction_rejection(exc, body_text, model_id=model_id)
            # 2026-12-22: LLM 代理安全拦截（blocked_provider_target）→ 403 属
            # 配置/安全问题，即使「额外重试状态码」勾选 403 也不重试。
            if status == 403:
                body_text = ""
                try:
                    body_text = exc.response.text or ""
                except Exception:  # noqa: BLE001 — 流式/已关闭响应读不出正文，按空处理
                    body_text = ""
                if _BLOCKED_PROVIDER_MARKER in body_text:
                    raise LLMError(
                        LLMErrorType.UNKNOWN,
                        f"LLM HTTP 错误: {status}",
                        status_code=status,
                        non_retryable=True,
                    )
            raise LLMError(LLMErrorType.UNKNOWN, f"LLM HTTP 错误: {status}", status_code=status)
        if isinstance(exc, (ValueError, KeyError)):  # noqa: UP038  (Py3.8: isinstance 不支持 X | Y)
            logger.error(f"LLM 响应解析失败: {exc}")
            raise LLMError(LLMErrorType.PARSING, f"LLM 响应格式异常: {exc}")
        logger.error(f"LLM 请求未知失败: {exc}")
        raise LLMError(LLMErrorType.UNKNOWN, f"LLM 请求失败: {exc}")

    @staticmethod
    def _convert_messages(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """转换消息格式"""
        result = []
        for msg in messages:
            entry = {"role": msg["role"], "content": msg["content"]}
            if "tool_calls" in msg:
                entry["tool_calls"] = msg["tool_calls"]
            if "tool_call_id" in msg:
                entry["tool_call_id"] = msg["tool_call_id"]
            result.append(entry)
        return result

    @staticmethod
    def _context_breakdown_snapshot(
        body: dict, prompt_tokens: Optional[int]
    ) -> Optional[dict]:
        """从最终请求 payload 构建上下文分类明细快照;任何失败返 None。"""
        try:
            from backend.chat.context_breakdown import build_breakdown_snapshot

            msgs = body.get("messages") or []
            tools = body.get("tools")
            if not msgs:
                logger.warning(
                    "context breakdown: body.messages 为空 (body keys=%s), 跳过",
                    list(body.keys()),
                )
                return None
            result = build_breakdown_snapshot(msgs, tools, prompt_tokens)
            # 诊断: 记录分类非零项, 便于排查全 NULL 问题
            nonzero = {
                k: v
                for k, v in (result.get("categories") or {}).items()
                if v and v > 0
            }
            logger.debug("context breakdown: %d msgs, tools=%s, 非零分类=%s", len(msgs), bool(tools), nonzero)
            return result
        except Exception as bd_err:  # noqa: BLE001 — 明细是增强信息
            logger.warning("context breakdown 异常: %s", bd_err, exc_info=True)
            return None

    @staticmethod
    def _parse_tool_calls(raw_tool_calls: list) -> List[LLMToolCall]:
        """解析工具调用"""
        result = []
        for tc in raw_tool_calls:
            result.append(
                LLMToolCall(
                    id=tc.get("id", ""),
                    name=tc["function"]["name"],
                    arguments=tc["function"].get("arguments", "{}"),
                )
            )
        return result

    @staticmethod
    def _extract_think_tags(content: str) -> Tuple[Optional[str], str]:
        """
        从 content 中提取 <think>...</think> 标签内容。

        Args:
            content: LLM 输出的原始内容

        Returns:
            (reasoning_content, clean_content) 元组
            - reasoning_content: 提取的思考内容，无标签则为 None
            - clean_content: 移除 <think> 标签后的内容
        """
        matches = THINK_TAG_RE.findall(content)

        if not matches:
            # 没有 <think> 标签
            return None, content

        # 合并所有思考内容
        reasoning = "".join(matches)

        # 从 content 中移除所有 <think> 标签
        clean_content = THINK_TAG_RE.sub("", content)

        return reasoning, clean_content

    # ------------------------------------------------------------------
    # 2026-11-26: 端点故障转移辅助
    # ------------------------------------------------------------------

    def _failover_hops(self) -> List[EndpointHop]:
        """当前请求的端点链；未配置时按 config 构造单跳（历史行为）。"""
        chain = getattr(self.config, "endpoint_chain", None)
        if chain:
            return list(chain)
        return [
            EndpointHop(
                endpoint_id=self.config.endpoint_id,
                base_url=self.config.base_url,
                api_key=self.config.api_key,
                provider=self.config.provider,
                model=self.config.model,
                fallback_model=self.config.fallback_model,
                reasoning_effort=self.config.reasoning_effort,
                thinking_budget=self.config.thinking_budget,
            )
        ]

    def _hop_matches_config(self, hop: EndpointHop) -> bool:
        """该 hop 是否就是 config 指向的主端点（可复用 ``_get_client``）。

        2026-11-26: 主端点冷却时会被构链后移，``chain[0]`` 可能是备用端点；
        此时必须按 hop 自身凭据建客户端，否则 URL/key 与 body.model 错配。
        """
        if hop.endpoint_id and self.config.endpoint_id:
            return hop.endpoint_id == self.config.endpoint_id
        return hop.base_url.rstrip("/") == self.config.base_url.rstrip("/")

    def _get_client_for_hop(self, hop: EndpointHop) -> httpx.AsyncClient:
        """非主跳的 HTTP 客户端（按 hop 的 base_url/api_key 构建并缓存）。"""
        key = f"{hop.endpoint_id or ''}::{hop.base_url}"
        cached = self._hop_clients.get(key)
        if cached is not None and not cached.is_closed:
            return cached
        headers: Dict[str, str] = {"Content-Type": "application/json"}
        headers.update(self.config.extra_headers)
        if self.config.use_proxy:
            backend = (self.config.backend_url or "http://127.0.0.1:8765").rstrip("/")
            client_base_url = f"{backend}/api/v1/llm"
            headers["X-LLM-Provider-Url"] = hop.base_url
            token = os.environ.get("SAGE_LOCAL_AUTH_TOKEN")
            if token:
                headers["X-Sage-Local-Authorization"] = f"Bearer {token}"
        else:
            client_base_url = hop.base_url.rstrip("/")
            if client_base_url.endswith("/v1"):
                client_base_url = client_base_url[: -len("/v1")]
        if hop.api_key:
            headers["Authorization"] = f"Bearer {hop.api_key}"
        client = httpx.AsyncClient(
            base_url=client_base_url,
            headers=headers,
            timeout=httpx.Timeout(self.config.timeout),
        )
        self._hop_clients[key] = client
        return client

    @staticmethod
    def _should_failover(
        llm_err: LLMError,
        *,
        nothing_yielded: bool = True,
        retry_status_codes: FrozenSet[int] = frozenset(),
    ) -> bool:
        """该错误是否应触发切换下一端点。

        - 可重试类错误（内置集合 + 用户在「额外重试状态码」勾选的 4xx）：
          单跳内重试耗尽后才走到这里 → 切换；
        - 认证类（401 / 403）：不重试，直接切换；
        - ``non_retryable``（模型不支持图片 / 代理安全拦截）：换端点也无济于事；
        - 流式已产出增量：不可重放，禁止切换。
        """
        if not nothing_yielded or llm_err.non_retryable:
            return False
        if (
            _is_retryable_error(llm_err, retry_status_codes)
            or llm_err.type == LLMErrorType.AUTH_FAILED
        ):
            return True
        return llm_err.status_code == 403

    @staticmethod
    def _record_hop_health(hop: EndpointHop, success: bool, reason: str = "") -> None:
        """被动健康上报；任何失败静默（健康簿记不得打断聊天）。"""
        if not hop.endpoint_id:
            return
        try:
            from backend.services.endpoint_health import get_health_registry

            registry = get_health_registry()
            if success:
                registry.record_success(hop.endpoint_id)
            else:
                registry.record_failure(hop.endpoint_id, reason)
        except Exception:  # noqa: BLE001 — fail-open
            logger.debug("endpoint health update skipped", exc_info=True)

    @staticmethod
    def _record_hop_failover(hop: EndpointHop) -> None:
        if not hop.endpoint_id:
            return
        try:
            from backend.services.endpoint_health import get_health_registry

            get_health_registry().record_failover(hop.endpoint_id)
        except Exception:  # noqa: BLE001 — fail-open
            logger.debug("endpoint failover counter skipped", exc_info=True)

    def _build_request_body(
        self,
        hop: EndpointHop,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]],
        tool_choice: Optional[str],
        *,
        stream: bool,
        include_usage: bool,
    ) -> Tuple[Dict[str, Any], Dict[str, str]]:
        """按 hop 构造请求体（chat 与流式共用）。

        Returns:
            ``(body, native_headers)`` —— body 是请求体；native_headers 是
            provider 原生压缩所需的额外 HTTP headers（无需时为空 dict）。
        """
        body: Dict[str, Any] = {
            "model": hop.model,
            "messages": self._convert_messages(messages),
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
        }
        if stream:
            body["stream"] = True
            if include_usage:
                body["stream_options"] = {"include_usage": True}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice or "auto"
        if hop.provider == "claude":
            body["max_tokens"] = self.config.max_tokens
        if hop.reasoning_effort is not None:
            body["reasoning_effort"] = hop.reasoning_effort
        if hop.thinking_budget is not None:
            body["thinking_budget"] = hop.thinking_budget
        native_headers = self._inject_native_compaction(body, hop.model)
        return body, native_headers

    def _inject_native_compaction(
        self, body: Dict[str, Any], model: str,
    ) -> Dict[str, str]:
        """M5(v6)：向请求体注入 provider 原生压缩参数（实验性）。

        仅当模型在 ``MODEL_NATIVE_COMPACTION`` 中配置且 ``enabled=True``
        时注入。注入失败或 provider 拒绝过该模型时静默跳过。

        Returns:
            额外 HTTP headers（如 Anthropic beta header），调用方需合并到请求中。
            无需额外 headers 时返回空 dict。
        """
        try:
            from backend.chat.native_compaction import build_native_compaction_body
            from backend.model_catalog.context import (
                DEFAULT_COMPACT_THRESHOLD_RATIO,
                model_context_window,
            )
        except ImportError:
            return {}
        window = self.config.context_window or model_context_window(model)
        local_trigger = int(window * DEFAULT_COMPACT_THRESHOLD_RATIO)
        fragment = build_native_compaction_body(model, local_trigger)
        if fragment is None:
            return {}
        body.update(fragment.get("body", {}))
        return dict(fragment.get("headers", {}))

    async def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Optional[str] = None,
        retry_callback: Optional[Callable[[RetryEvent], None]] = None,
        failover_callback: Optional[Callable[[FailoverEvent], None]] = None,
    ) -> LLMResponse:
        """
        发送聊天请求（非流式）

        Args:
            messages: 消息列表，每条包含 role 和 content
            tools: OpenAI 格式工具 schema 列表（可选）
            tool_choice: "auto" | "none" | "required"（默认 "auto"，仅当 tools 非空时写入请求体）
            retry_callback: 重试回调函数，签名 callback(RetryEvent)（可选）

        Returns:
            LLM 回复
        """
        start_time = time.time()
        hops = self._failover_hops()
        hop_index = 0
        hop_errors: List[str] = []
        # 实际尝试过的端点数 —— 仅当确实发生切换（>1）时错误消息才汇总端点列表；
        # 不可重试错误（如代理安全拦截 403）在第一跳即终止时不应声称「已尝试 N 个端点」。
        hops_attempted = 0
        while True:
            hop = hops[hop_index]
            hops_attempted += 1
            # 仅当 hop 就是 config 主端点时才复用 _get_client；主端点冷却被
            # 后移等场景下 chain[0] 可能是备用端点，必须按 hop 凭据建客户端。
            client = (
                self._get_client()
                if hop_index == 0 and self._hop_matches_config(hop)
                else self._get_client_for_hop(hop)
            )
            body, native_headers = self._build_request_body(
                hop, messages, tools, tool_choice, stream=False, include_usage=False
            )

            # Task 5 (2026-09-15): capture pricing snapshot before request
            price_snapshot = _capture_price_snapshot(hop.endpoint_id, hop.model)

            # 2026-10-25: 动态超时调整 — 根据模型和上下文长度计算
            dynamic_timeout = self.config.compute_dynamic_timeout(body["messages"])
            # 超时在每次尝试开头设置（见下方 attempt_timeout），以受剩余预算约束。

            # L3 重试退避: 限流/服务端错误/超时/网络失败按指数退避重试
            # （尊重 retry-after）。请求整体重放安全——非流式,无部分产出。
            # 2026-12-22: 用户在「额外重试状态码」勾选的 4xx 也走同一套退避。
            max_attempts, base_delay, max_delay, total_budget, retry_status_codes = (
                _retry_settings()
            )
            attempt = 0
            fallback_used = False
            retry_started = _retry_now()
            has_failed_once = False
            last_llm_err: Optional[LLMError] = None
            hop_failed = False
            try:
                while True:
                    attempt += 1
                    # 2026-11-03: 单次请求超时受剩余预算约束（首次尝试不受限）。
                    attempt_timeout = dynamic_timeout
                    if total_budget > 0 and has_failed_once:
                        remaining_now = total_budget - (_retry_now() - retry_started)
                        if remaining_now <= _LLM_RETRY_MIN_ATTEMPT_S:
                            raise _retry_budget_exhausted_error(
                                last_llm_err
                                or LLMError(LLMErrorType.TIMEOUT, "重试预算耗尽"),
                                attempt - 1,
                                max_attempts,
                                0.0,
                                total_budget,
                            )
                        attempt_timeout = min(dynamic_timeout, remaining_now)
                    client.timeout = httpx.Timeout(attempt_timeout)
                    request_headers = {
                        **native_headers,
                        **self._proxy_timeout_headers(attempt_timeout),
                    }
                    try:
                        response = await client.post(
                            "/v1/chat/completions",
                            json=body,
                            **({"headers": request_headers} if request_headers else {}),
                        )
                        response.raise_for_status()
                        data = response.json()
                        break
                    except Exception as e:
                        try:
                            self._raise_classified_error(e, model_id=hop.model)  # 总是抛出
                        except LLMError as llm_err:
                            last_llm_err = llm_err
                            has_failed_once = True
                            if (
                                attempt >= max_attempts
                                or not _is_retryable_error(llm_err, retry_status_codes)
                            ):
                                # D-1 (round5 批次 D): 主模型重试耗尽 → 降级
                                # fallback_model 再来一轮（每实例至多一次）。
                                # 2026-11-26: fallback_model 仅由主跳携带。
                                if (
                                    not fallback_used
                                    and hop.fallback_model
                                    and hop.fallback_model != body.get("model")
                                    and _is_retryable_error(llm_err, retry_status_codes)
                                ):
                                    fallback_used = True
                                    body["model"] = hop.fallback_model
                                    attempt = 0
                                    logger.warning(
                                        "LLM 主模型重试耗尽(%s), 降级 fallback model: %s",
                                        llm_err.message,
                                        hop.fallback_model,
                                    )
                                    continue
                                raise
                            delay = _retry_backoff_seconds(
                                llm_err, attempt, base_delay, max_delay
                            )
                            elapsed_now = _retry_now() - retry_started
                            budget_remaining: Optional[float] = None
                            next_attempt_timeout: Optional[float] = None
                            if total_budget > 0:
                                budget_remaining = total_budget - (elapsed_now + delay)
                                if budget_remaining < _LLM_RETRY_MIN_ATTEMPT_S:
                                    raise _retry_budget_exhausted_error(
                                        llm_err, attempt, max_attempts, delay, total_budget
                                    )
                                next_attempt_timeout = min(dynamic_timeout, budget_remaining)
                            logger.warning(
                                "LLM 请求失败(%s/%s): %s — %.1fs 后重试",
                                attempt,
                                max_attempts,
                                llm_err.message,
                                delay,
                            )
                            # 推送重试事件到回调（如 SSE）
                            if retry_callback:
                                retry_callback(
                                    RetryEvent(
                                        attempt=attempt,
                                        max_attempts=max_attempts,
                                        error_type=llm_err.type.value,
                                        error_message=llm_err.message,
                                        delay=delay,
                                        elapsed_s=max(0.0, elapsed_now),
                                        attempt_timeout_s=next_attempt_timeout,
                                        budget_total_s=total_budget
                                        if total_budget > 0
                                        else None,
                                        budget_remaining_s=budget_remaining,
                                    )
                                )
                            await asyncio.sleep(delay)
            except LLMError as hop_err:
                hop_failed = True
                last_llm_err = hop_err

            if not hop_failed:
                self._record_hop_health(hop, True)
                break

            self._record_hop_health(hop, False, last_llm_err.type.value)
            hop_errors.append(
                f"{hop.endpoint_name or hop.endpoint_id or hop.base_url}: "
                f"{last_llm_err.message}"
            )
            if (
                self._should_failover(last_llm_err, retry_status_codes=retry_status_codes)
                and hop_index + 1 < len(hops)
            ):
                next_hop = hops[hop_index + 1]
                self._record_hop_failover(hop)
                if failover_callback is not None:
                    failover_callback(
                        FailoverEvent(
                            from_endpoint=hop.endpoint_id,
                            from_endpoint_name=hop.endpoint_name,
                            to_endpoint=next_hop.endpoint_id,
                            to_endpoint_name=next_hop.endpoint_name,
                            reason=last_llm_err.type.value,
                            hop_index=hop_index,
                            total_hops=len(hops),
                        )
                    )
                logger.warning(
                    "LLM 端点失败(%s), 切换到下一端点: %s",
                    hop.endpoint_id or hop.base_url,
                    next_hop.endpoint_id or next_hop.base_url,
                )
                hop_index += 1
                continue
            if hops_attempted > 1:
                raise LLMError(
                    last_llm_err.type,
                    f"{last_llm_err.message}（已尝试 {hops_attempted} 个端点："
                    + "；".join(hop_errors)
                    + "）",
                    status_code=last_llm_err.status_code,
                    retry_after=last_llm_err.retry_after,
                )
            raise last_llm_err

        elapsed = time.time() - start_time
        logger.debug(f"LLM 响应耗时: {elapsed:.2f}s")

        choices = data.get("choices", [])
        if not choices:
            raise LLMError(LLMErrorType.PARSING, "LLM 返回空响应(无 choices)")

        choice = choices[0]
        msg_data = choice.get("message", {})
        content = msg_data.get("content", "")

        # 提取 reasoning_content（多提供商兼容）
        # Anthropic Claude 使用 reasoning_content 字段
        # OpenAI o1/o3 使用 reasoning 或 reasoning_content 字段
        # DeepSeek 使用 reasoning_content 字段
        # 优先使用 reasoning_content，其次 reasoning
        reasoning_content = msg_data.get("reasoning_content") or msg_data.get("reasoning")

        # 某些 LLM 提供商（如 DeepSeek）会把思考内容用 <think> 标签包裹在 content 中
        # 始终清理 content 中的 <think> 标签，无论 reasoning_content 字段是否存在
        if content:
            parsed_reasoning, parsed_content = self._extract_think_tags(content)
            # 如果 reasoning_content 字段为空，使用解析出的思考内容
            if not reasoning_content and parsed_reasoning is not None:
                reasoning_content = parsed_reasoning
            # 更新 content（移除 <think> 标签）
            content = parsed_content

        tool_calls = []
        if msg_data.get("tool_calls"):
            tool_calls = self._parse_tool_calls(msg_data["tool_calls"])

        # 部分网关/内容过滤响应会带 "usage": null — `data.get("usage", {})`
        # 拿到 None, 下方 usage.get(...) 抛 AttributeError 绕过全部重试分类。
        usage = data.get("usage") or {}

        # ===== M6 USAGE BEGIN: 规范化 usage + 记录到全局 tracker =====
        # tracker 故障永不影响 chat 返回 (fail-open)。
        usage_dict: Optional[Dict[str, int]] = None
        if isinstance(usage, dict) and usage:
            usage_dict = {
                "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                "completion_tokens": int(usage.get("completion_tokens") or 0),
                "total_tokens": int(usage.get("total_tokens") or 0),
                # L4: 缓存命中拆账（OpenAI details / DeepSeek / Anthropic 形态归一）
                "cached_tokens": extract_cached_tokens(usage),
            }
            try:
                from backend.services.usage_tracker import usage_tracker

                usage_tracker.record(
                    data.get("model", hop.model),
                    usage_dict["prompt_tokens"],
                    usage_dict["completion_tokens"],
                    session_id=self.session_id,
                    cached_tokens=usage_dict["cached_tokens"],
                    cache_creation_tokens=extract_cache_write_tokens(usage),
                    endpoint_id=hop.endpoint_id,
                    price_snapshot=price_snapshot,
                    context_breakdown=self._context_breakdown_snapshot(
                        body, usage_dict["prompt_tokens"]
                    ),
                    latency_ms=int(elapsed * 1000),
                )
            except Exception as usage_err:
                logger.debug("usage tracking skipped: %s", usage_err)
        # ===== M6 USAGE END =====

        return LLMResponse(
            content=content,
            reasoning_content=reasoning_content,
            model=data.get("model", hop.model),
            finish_reason=choice.get("finish_reason"),
            tool_calls=tool_calls,
            input_tokens=usage.get("prompt_tokens", 0),
            output_tokens=usage.get("completion_tokens", 0),
            total_tokens=usage.get("total_tokens", 0),
            usage=usage_dict,
            raw=data,
            latency_ms=int(elapsed * 1000),
        )

    async def chat_stream(self, messages: List[Dict[str, Any]]) -> AsyncGenerator[str, None]:
        """
        发送聊天请求（流式）

        Args:
            messages: 消息列表

        Yields:
            每个 chunk 的文本内容

        Raises:
            LLMError: 与 ``chat()`` 同一套分类规则（Task 11 已关闭）：
                超时 → TIMEOUT，连接失败 → NETWORK，HTTP 状态码 →
                AUTH_FAILED / RATE_LIMITED / SERVER_ERROR / UNKNOWN，
                解析失败 → PARSING。
        """
        client = self._get_client()

        body = {
            "model": self.config.model,
            "messages": self._convert_messages(messages),
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
            "stream": True,
        }

        if self.config.reasoning_effort is not None:
            body["reasoning_effort"] = self.config.reasoning_effort
        if self.config.thinking_budget is not None:
            body["thinking_budget"] = self.config.thinking_budget
        native_headers = self._inject_native_compaction(body, self.config.model)
        # 2026-12-24: 与 chat()/_chat_stream_events_raw 同口径 —— 携带本次请求的
        # 超时预算头，代理据此对齐上游读超时（本路径超时 = config.timeout）。
        request_headers = {
            **native_headers,
            **self._proxy_timeout_headers(self.config.timeout),
        }

        # ===== M6 USAGE BEGIN: 流式 usage 捕获 (final chunk 若携带 usage) =====
        stream_model: str = self.config.model
        stream_usage: Optional[Dict[str, Any]] = None
        # Task 5 (2026-09-15): capture pricing snapshot before stream
        price_snapshot = _capture_price_snapshot(
            self.config.endpoint_id, self.config.model
        )
        # ===== M6 USAGE END =====

        try:
            async with client.stream(
                "POST", "/v1/chat/completions",
                json=body,
                **({"headers": request_headers} if request_headers else {}),
            ) as response:
                response.raise_for_status()

                async for line in response.aiter_lines():
                    if not line.startswith("data: "):
                        continue

                    data_str = line[6:]
                    if data_str.strip() == "[DONE]":
                        break

                    try:
                        data = json.loads(data_str)
                        # ===== M6 USAGE BEGIN =====
                        if isinstance(data.get("model"), str):
                            stream_model = data["model"]
                        if isinstance(data.get("usage"), dict):
                            stream_usage = data["usage"]
                        # ===== M6 USAGE END =====
                        choices = data.get("choices", [])
                        if choices:
                            delta = choices[0].get("delta", {})
                            content = delta.get("content", "")
                            if content:
                                yield content
                    except json.JSONDecodeError:
                        continue

            # ===== M6 USAGE BEGIN: 流结束后记录 (tracker 故障 fail-open) =====
            if isinstance(stream_usage, dict) and stream_usage:
                try:
                    from backend.services.usage_tracker import usage_tracker

                    usage_tracker.record(
                        stream_model,
                        int(stream_usage.get("prompt_tokens") or 0),
                        int(stream_usage.get("completion_tokens") or 0),
                        session_id=self.session_id,
                        cached_tokens=extract_cached_tokens(stream_usage),
                        cache_creation_tokens=extract_cache_write_tokens(stream_usage),
                        endpoint_id=self.config.endpoint_id,
                        price_snapshot=price_snapshot,
                        context_breakdown=self._context_breakdown_snapshot(
                            body, int(stream_usage.get("prompt_tokens") or 0)
                        ),
                    )
                except Exception as usage_err:
                    logger.debug("usage tracking (stream) skipped: %s", usage_err)
            # ===== M6 USAGE END =====

        except Exception as e:
            self._raise_classified_error(e, model_id=self.config.model)

    async def chat_stream_events(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Optional[str] = None,
    ) -> AsyncGenerator[Tuple[str, Any], None]:
        """流式 chat（L2 真流式）拦截器（DSH 对标 R8，B3）。

        三态（env 控制，均未设时完全旁路 —— 生产行为零变化）：

        - ``SAGE_LLM_REPLAY_DIR``：回放模式 —— 不联网，从录制目录按序
          重放事件流（录制/回放测试与离线开发用）；
        - ``SAGE_LLM_RECORD_DIR``：录制模式 —— 真实请求照常发出，事件流
          tee 到 NDJSON 录制文件；
        - 其余：直接透传 ``_chat_stream_events_raw``。
        """
        replay_dir = os.getenv("SAGE_LLM_REPLAY_DIR")
        if replay_dir:
            from backend.core.legacy.llm_record_replay import replay_stream_events

            async for event in replay_stream_events(replay_dir):
                yield event
            return
        record_dir = os.getenv("SAGE_LLM_RECORD_DIR")
        if record_dir:
            from backend.core.legacy.llm_record_replay import record_stream_events

            async for event in record_stream_events(
                record_dir,
                self._chat_stream_events_raw(messages, tools, tool_choice),
            ):
                yield event
            return
        async for event in self._chat_stream_events_raw(messages, tools, tool_choice):
            yield event

    async def _chat_stream_events_raw(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: Optional[str] = None,
    ) -> AsyncGenerator[Tuple[str, Any], None]:
        """流式 chat（L2 真流式）：内容/推理增量实时产出，工具调用增量聚合。

        与 ``chat_stream``（纯文本、无 tools、无聚合）的区别：本方法发送
        ``tools`` 与 ``stream_options.include_usage``，yield 结构化事件元组：

        - ``("content_delta", str)``      内容增量（原始流，未做 <think> 清理）
        - ``("reasoning_delta", str)``    推理增量（delta.reasoning_content / reasoning）
        - ``("tool_call_delta", dict)``   P2-O 工具参数增量
          （``{index, id, name, arguments_delta}``；ACTING 之前实时下发，
          前端据渲染草稿工具卡）
        - ``("response", LLMResponse)``   流结束（终值仅 yield 一次）：content 为
          全量（已做 <think> 提取），tool_calls 为聚合结果，usage 已记入 tracker

        请求失败时抛 ``LLMError``（与 ``chat()`` 同一套分类规则）。首个事件
        之前失败（如上游不支持 stream+tools 返回 4xx）时调用方可安全回退
        ``chat()`` 非流式；**已产出 content_delta / tool_call_delta 之后**失败不可重放，应按
        失败终止。调用方（agent.run_loop）据 ``stream_unsupported`` 标记跳过
        后续迭代的流式尝试。

        Args:
            messages: 消息列表
            tools: OpenAI 格式工具 schema 列表（可选）
            tool_choice: "auto" | "none" | "required"
        """
        hops = self._failover_hops()
        hop_index = 0
        hop_errors: List[str] = []
        hops_attempted = 0
        # 第二轮 C1: 首字延迟 / 总耗时计时（含重试等待与跨端点切换，即用户实际等待的时间）
        stream_started = time.monotonic()
        first_token_at: Optional[float] = None
        while True:
            hop = hops[hop_index]
            hops_attempted += 1
            # 仅当 hop 就是 config 主端点时才复用 _get_client；主端点冷却被
            # 后移等场景下 chain[0] 可能是备用端点，必须按 hop 凭据建客户端。
            client = (
                self._get_client()
                if hop_index == 0 and self._hop_matches_config(hop)
                else self._get_client_for_hop(hop)
            )
            body, native_headers = self._build_request_body(
                hop, messages, tools, tool_choice, stream=True, include_usage=True
            )

            aggregator = StreamToolCallAggregator()
            content_parts: List[str] = []
            reasoning_parts: List[str] = []
            finish_reason: Optional[str] = None
            # P2-O：已下发过 tool_call_delta —— 计入 nothing_yielded（增量后失败
            # 不可重放，否则草稿参数会重复拼接）。
            saw_tool_delta = False
            stream_model: str = hop.model
            stream_usage: Optional[Dict[str, Any]] = None
            # Task 5 (2026-09-15): capture pricing snapshot before stream
            price_snapshot = _capture_price_snapshot(hop.endpoint_id, hop.model)

            # 2026-10-25: 动态超时调整 — 根据模型和上下文长度计算
            dynamic_timeout = self.config.compute_dynamic_timeout(body["messages"])
            # 超时在每次尝试开头设置（见下方 attempt_timeout），以受剩余预算约束。

            # L3 重试退避（流式版）: 仅在"尚未产出任何增量"时重试——此时重放
            # 安全（调用方没收到过任何事件）;已有增量后失败无法安全重放,按原
            # 错误面终止（调用方语义见 run_loop）。
            # 2026-12-22: 用户在「额外重试状态码」勾选的 4xx 也走同一套退避。
            max_attempts, base_delay, max_delay, total_budget, retry_status_codes = (
                _retry_settings()
            )
            attempt = 0
            fallback_used = False
            # 2026-11-03: 预算现在计入在途请求耗时；记录上一次失败，供"预算不足以
            # 再发起一次尝试"时保留原始错误类型/状态码。
            has_failed_once = False
            # 2026-11-26: 与非流式同口径 —— 每跳各自享有一份重试预算
            #（stream_started 仅用于耗时/首字延迟指标；首跳复用同一时钟样本，
            # 避免多取一次 monotonic 干扰调用方/测试对时钟采样的假设）。
            retry_started = stream_started if hop_index == 0 else _retry_now()
            last_llm_err = None
            hop_failed = False
            try:
                while True:
                    attempt += 1
                    # 2026-11-03: 单次请求超时不再固定为 dynamic_timeout，而是受剩余
                    # 预算约束 —— 否则 180s 预算下仍可能多等一个完整超时（实测 86s）。
                    attempt_timeout = dynamic_timeout
                    if total_budget > 0 and has_failed_once:
                        elapsed_now = _retry_now() - retry_started
                        remaining_now = total_budget - elapsed_now
                        if has_failed_once:
                            if remaining_now <= _LLM_RETRY_MIN_ATTEMPT_S:
                                raise _retry_budget_exhausted_error(
                                    last_llm_err
                                    or LLMError(LLMErrorType.TIMEOUT, "重试预算耗尽"),
                                    attempt - 1,
                                    max_attempts,
                                    0.0,
                                    total_budget,
                                )
                            attempt_timeout = min(dynamic_timeout, remaining_now)
                            # 退避结束、请求即将发出：让前端从"倒计时"切换到
                            # "请求在途，已等待 Ns"（对标 Claude Code 的 Waiting 横幅）。
                            yield (
                                "retry_attempt_started",
                                RetryAttemptStartedEvent(
                                    attempt=attempt,
                                    elapsed_s=max(0.0, elapsed_now),
                                    attempt_timeout_s=attempt_timeout,
                                    budget_remaining_s=max(0.0, remaining_now),
                                ),
                            )
                    client.timeout = httpx.Timeout(attempt_timeout)
                    request_headers = {
                        **native_headers,
                        **self._proxy_timeout_headers(attempt_timeout),
                    }
                    try:
                        async with client.stream(
                            "POST", "/v1/chat/completions", json=body,
                            **({"headers": request_headers} if request_headers else {}),
                        ) as response:
                            if response.status_code >= 400:
                                # 预读错误体：代理的 upstream_timeout 标记在 body 里；
                                # 流式响应不预读则 .text 抛 ResponseNotRead，分类拿不到标记。
                                await response.aread()
                            response.raise_for_status()

                            async for line in response.aiter_lines():
                                if not line.startswith("data: "):
                                    continue
                                data_str = line[6:]
                                if data_str.strip() == "[DONE]":
                                    break
                                try:
                                    data = json.loads(data_str)
                                except json.JSONDecodeError:
                                    continue

                                if isinstance(data.get("model"), str):
                                    stream_model = data["model"]
                                if isinstance(data.get("usage"), dict) and data["usage"]:
                                    stream_usage = data["usage"]

                                choices = data.get("choices", [])
                                if not choices:
                                    continue
                                choice = choices[0]
                                if choice.get("finish_reason"):
                                    finish_reason = choice["finish_reason"]
                                delta = choice.get("delta") or {}

                                reasoning_piece = delta.get(
                                    "reasoning_content"
                                ) or delta.get("reasoning")
                                if isinstance(reasoning_piece, str) and reasoning_piece:
                                    first_token_at = first_token_at or time.monotonic()
                                    reasoning_parts.append(reasoning_piece)
                                    yield ("reasoning_delta", reasoning_piece)

                                content_piece = delta.get("content")
                                if isinstance(content_piece, str) and content_piece:
                                    first_token_at = first_token_at or time.monotonic()
                                    content_parts.append(content_piece)
                                    yield ("content_delta", content_piece)

                                if delta.get("tool_calls"):
                                    for _td in aggregator.feed(delta["tool_calls"]):
                                        # TTFT 只计文本/推理首 token（既有契约
                                        # test_generation_stats：无文本流 first_token_ms=None）
                                        saw_tool_delta = True
                                        yield ("tool_call_delta", _td)
                        break  # 流正常结束

                    except Exception as e:
                        try:
                            self._raise_classified_error(e, model_id=hop.model)  # 总是抛出
                        except LLMError as llm_err:
                            last_llm_err = llm_err
                            has_failed_once = True
                            nothing_yielded = (
                                not content_parts
                                and not reasoning_parts
                                and not saw_tool_delta
                            )
                            can_fallback = (
                                not fallback_used
                                and hop.fallback_model
                                and hop.fallback_model != body.get("model")
                            )
                            # 已产出增量后失败无法安全重放：调用方（agent.run_loop 的
                            # _saw_content_delta 契约）已把前一段增量实时下发给用户，
                            # 换模型从零重放会造成内容重复/拼接错乱 — 无条件终止。
                            if not nothing_yielded:
                                raise
                            if (
                                attempt >= max_attempts
                                or not _is_retryable_error(llm_err, retry_status_codes)
                            ):
                                # D-1 (round5 批次 D): 主模型重试耗尽且未产出任何增量 →
                                # 降级 fallback_model 再来一轮（每实例至多一次）。
                                # 与 chat() 同口径：仅对可重试类型的失败降级；
                                # 鉴权/参数类错误换模型也无济于事，直接 raise。
                                if can_fallback and _is_retryable_error(
                                    llm_err, retry_status_codes
                                ):
                                    fallback_used = True
                                    body["model"] = hop.fallback_model
                                    attempt = 0
                                    logger.warning(
                                        "LLM 流式主模型重试耗尽(%s), 降级 fallback model: %s",
                                        llm_err.message,
                                        hop.fallback_model,
                                    )
                                    aggregator = StreamToolCallAggregator()
                                    content_parts = []
                                    reasoning_parts = []
                                    saw_tool_delta = False
                                    finish_reason = None
                                    stream_usage = None
                                    continue
                                raise
                            delay = _retry_backoff_seconds(
                                llm_err, attempt, base_delay, max_delay
                            )
                            elapsed_now = _retry_now() - retry_started
                            budget_remaining: Optional[float] = None
                            next_attempt_timeout: Optional[float] = None
                            if total_budget > 0:
                                budget_remaining = total_budget - (elapsed_now + delay)
                                if budget_remaining < _LLM_RETRY_MIN_ATTEMPT_S:
                                    raise _retry_budget_exhausted_error(
                                        llm_err, attempt, max_attempts, delay, total_budget
                                    )
                                next_attempt_timeout = min(dynamic_timeout, budget_remaining)
                            logger.warning(
                                "LLM 流式请求失败(%s/%s): %s — %.1fs 后重试",
                                attempt,
                                max_attempts,
                                llm_err.message,
                                delay,
                            )
                            # 推送重试事件：与 content_delta 同一事件通道，agent.run_loop
                            # 转成 AgentEvent 后由 SSE 下发，前端实时显示"重试中"。
                            yield (
                                "retry",
                                RetryEvent(
                                    attempt=attempt,
                                    max_attempts=max_attempts,
                                    error_type=llm_err.type.value,
                                    error_message=llm_err.message,
                                    delay=delay,
                                    elapsed_s=max(0.0, elapsed_now),
                                    attempt_timeout_s=next_attempt_timeout,
                                    budget_total_s=total_budget
                                    if total_budget > 0
                                    else None,
                                    budget_remaining_s=budget_remaining,
                                ),
                            )
                            # 重置累积器,保证重放从零开始
                            aggregator = StreamToolCallAggregator()
                            content_parts = []
                            reasoning_parts = []
                            saw_tool_delta = False
                            finish_reason = None
                            stream_usage = None
                            # 2026-10-26: 退避等待期间每 5s 发一次 heartbeat 事件,
                            # 喂前端 watchdog 防止误杀流。delay <= 0 时不 sleep。
                            _hb_interval = 5.0
                            _hb_elapsed = 0.0
                            while _hb_elapsed < delay:
                                await asyncio.sleep(min(_hb_interval, delay - _hb_elapsed))
                                _hb_elapsed += _hb_interval
                                yield ("heartbeat", None)
            except LLMError as hop_err:
                hop_failed = True
                last_llm_err = hop_err

            if not hop_failed:
                self._record_hop_health(hop, True)
                break

            nothing_yielded = (
                not content_parts and not reasoning_parts and not saw_tool_delta
            )
            self._record_hop_health(hop, False, last_llm_err.type.value)
            hop_errors.append(
                f"{hop.endpoint_name or hop.endpoint_id or hop.base_url}: "
                f"{last_llm_err.message}"
            )
            if self._should_failover(
                last_llm_err,
                nothing_yielded=nothing_yielded,
                retry_status_codes=retry_status_codes,
            ) and hop_index + 1 < len(hops):
                next_hop = hops[hop_index + 1]
                self._record_hop_failover(hop)
                yield (
                    "failover",
                    FailoverEvent(
                        from_endpoint=hop.endpoint_id,
                        from_endpoint_name=hop.endpoint_name,
                        to_endpoint=next_hop.endpoint_id,
                        to_endpoint_name=next_hop.endpoint_name,
                        reason=last_llm_err.type.value,
                        hop_index=hop_index,
                        total_hops=len(hops),
                    ),
                )
                logger.warning(
                    "LLM 流式端点失败(%s), 切换到下一端点: %s",
                    hop.endpoint_id or hop.base_url,
                    next_hop.endpoint_id or next_hop.base_url,
                )
                aggregator = StreamToolCallAggregator()
                content_parts = []
                reasoning_parts = []
                saw_tool_delta = False
                finish_reason = None
                stream_usage = None
                hop_index += 1
                continue
            if hops_attempted > 1 and nothing_yielded:
                raise LLMError(
                    last_llm_err.type,
                    f"{last_llm_err.message}（已尝试 {hops_attempted} 个端点："
                    + "；".join(hop_errors)
                    + "）",
                    status_code=last_llm_err.status_code,
                    retry_after=last_llm_err.retry_after,
                )
            raise last_llm_err

        raw_content = "".join(content_parts)
        reasoning_content = "".join(reasoning_parts) or None
        if raw_content:
            # <think> 标签清理与 chat() 同口径：字段缺失时用标签内容兜底。
            # 已知限制：流式期间 <think> 原文会先以 content_delta 下发,
            # 最终 response.content 为清理后的版本（DONE 收尾对齐）。
            parsed_reasoning, parsed_content = self._extract_think_tags(raw_content)
            if not reasoning_content and parsed_reasoning is not None:
                reasoning_content = parsed_reasoning
            raw_content = parsed_content

        latency_ms = int((time.monotonic() - stream_started) * 1000)
        first_token_ms = (
            None if first_token_at is None else int((first_token_at - stream_started) * 1000)
        )
        usage_dict: Optional[Dict[str, int]] = None
        if isinstance(stream_usage, dict) and stream_usage:
            usage_dict = {
                "prompt_tokens": int(stream_usage.get("prompt_tokens") or 0),
                "completion_tokens": int(stream_usage.get("completion_tokens") or 0),
                "total_tokens": int(stream_usage.get("total_tokens") or 0),
                # L4: 缓存命中拆账（与 chat() 同口径）
                "cached_tokens": extract_cached_tokens(stream_usage),
            }
            try:
                from backend.services.usage_tracker import usage_tracker

                usage_tracker.record(
                    stream_model,
                    usage_dict["prompt_tokens"],
                    usage_dict["completion_tokens"],
                    session_id=self.session_id,
                    cached_tokens=usage_dict["cached_tokens"],
                    cache_creation_tokens=extract_cache_write_tokens(stream_usage),
                    endpoint_id=hop.endpoint_id,
                    price_snapshot=price_snapshot,
                    context_breakdown=self._context_breakdown_snapshot(
                        body, usage_dict["prompt_tokens"]
                    ),
                    first_token_ms=first_token_ms,
                    latency_ms=latency_ms,
                )
            except Exception as usage_err:
                logger.debug("usage tracking (stream) skipped: %s", usage_err)

        yield (
            "response",
            LLMResponse(
                content=raw_content,
                reasoning_content=reasoning_content,
                model=stream_model,
                finish_reason=finish_reason,
                tool_calls=aggregator.build(),
                input_tokens=usage_dict["prompt_tokens"] if usage_dict else 0,
                output_tokens=usage_dict["completion_tokens"] if usage_dict else 0,
                total_tokens=usage_dict["total_tokens"] if usage_dict else 0,
                usage=usage_dict,
                first_token_ms=first_token_ms,
                latency_ms=latency_ms,
            ),
        )

    async def complete(
        self,
        prompt: str,
        retry_callback: Optional[Callable[[RetryEvent], None]] = None,
    ) -> str:
        """
        简单补全接口

        Args:
            prompt: 提示文本
            retry_callback: 重试事件回调（2026-11-03：压缩等后台调用可借此
                把重试状态透出到聊天流，避免长时间"无解释等待"）

        Returns:
            补全结果文本
        """
        messages = [{"role": "user", "content": prompt}]
        response = await self.chat(messages, retry_callback=retry_callback)
        return response.content

    def to_dict(self) -> Dict[str, Any]:
        """导出配置信息"""
        return {
            "provider": self.config.provider,
            "model": self.config.model,
            "base_url": self.config.base_url,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
        }
