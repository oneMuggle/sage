"""Shared Pydantic models for /settings endpoint payloads.

Task 1 round 1 (2026-08-24): ``EndpointPayload`` + ``SettingsPayload`` 必须
**Pydantic 1 / Pydantic 2 双兼容**:

- main 分支跑 Python 3.11 + Pydantic 2.5 (用 ``model_config`` + ``field_validator``)
- release/win7 分支跑 Python 3.8 + Pydantic 1.10 (用 ``class Config`` + ``validator``)

策略:

- 字段声明两边都能跑 (``Optional[X]`` 是 typing 写法, Pydantic 1/2 都支持)
- ``protocol`` 字段用 ``Literal[...]`` (typing 标准, Pydantic 1/2 都识别)
- 配置用 ``class Config`` (Pydantic 1 原生; Pydantic 2 通过 ``Config`` 兼容层读取,
  会发 ``PydanticDeprecatedSince20`` 警告但仍生效) —— 比 ``model_config`` + 条件
  if-else 简单, 不会被 ``class`` 体内的条件 ``if`` 影响
- 所有值校验 (``timezone`` / ``protocol`` / ``localModelPath``) **不**用
  ``@field_validator`` 装饰器, 而是在 route handler 里显式调
  ``backend.data.settings_canonicalizer.validate_settings_payload`` —— 完全
  避开 Pydantic 1 vs 2 装饰器语法差异
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel

# Task 1 round 1: ``protocol`` 字段用 ``Literal`` 收紧 — 与前端
# ``src/entities/setting/types.ts:EndpointProtocol`` 同步. Pydantic 1.10+
# 与 Pydantic 2 都识别 typing.Literal, 校验逻辑等价于枚举.
# 4 个值与 ``backend.data.settings_canonicalizer.LEGAL_PROTOCOLS`` 对齐,
# 后者是 canonicalizer 层的最终守门 (handler 在 Pydantic 校验后兜底再校一遍).
EndpointProtocolLiteral = Literal[
    "openai-compatible", "anthropic", "gemini", "ollama"
]


def model_dump_compat(model: BaseModel, **kwargs: Any) -> Dict[str, Any]:
    """Serialize a Pydantic model on both v1 and v2.

    Pydantic 2 exposes ``model_dump`` while Pydantic 1 only provides ``dict``.
    Keeping this boundary helper beside the shared request models prevents route
    handlers from accidentally reintroducing a v2-only call on the Win7 path.
    """
    dump = getattr(model, "model_dump", None)
    if callable(dump):
        return dump(**kwargs)
    return model.dict(**kwargs)


def model_dump_json_compat(model: BaseModel, **kwargs: Any) -> str:
    """Serialize a Pydantic model to JSON string on both v1 and v2.

    Pydantic 2 exposes ``model_dump_json`` while Pydantic 1 only provides ``json``.
    """
    dump_json = getattr(model, "model_dump_json", None)
    if callable(dump_json):
        return dump_json(**kwargs)
    return model.json(**kwargs)


def model_validate_compat(model_cls: type, data: Any) -> BaseModel:
    """Validate and construct a Pydantic model on both v1 and v2.

    Pydantic 2 exposes ``model_validate`` while Pydantic 1 only provides ``parse_obj``.
    """
    validate = getattr(model_cls, "model_validate", None)
    if callable(validate):
        return validate(data)
    return model_cls.parse_obj(data)


# --------------------------------------------------------------------------
# EndpointPayload — Task 1 (2026-08-23): 含 4 协议 + modelId + localModelPath.
# --------------------------------------------------------------------------

class EndpointPayload(BaseModel):
    """单条 endpoint 配置 payload.

    字段顺序与 ``backend/data/settings_canonicalizer.py:LEGAL_ENDPOINT_KEYS``
    一致 (便于 contract test 对比). 字段命名走 camelCase (与前端 AppSettings
    TypeScript interface 字段一一对齐).

    ``extra = "allow"`` intentionally preserves unknown endpoint keys until the
    canonicalizer runs.  The canonicalizer owns the legacy contract and translates
    unknown nested keys to the endpoint's historical HTTP 400 response instead of
    Pydantic's pre-handler 422.  This is required for both legacy clients and the
    hex route's existing schema-drift diagnostics.
    """

    # --- Pydantic 1 + 2 双兼容 config ---
    # ``class Config`` 在 Pydantic 2 是 deprecated 但仍可用 (兼容层). Pydantic 1
    # 原生支持. 这是最简洁的跨版本写法, 不需要条件 ``if`` 分支.
    class Config:  # noqa: D401 — Pydantic 1/2 双兼容配置
        extra = "allow"

    # ----- EndpointConfig 字段 (与 types.ts:EndpointConfig 同步) -----
    id: Optional[str] = None
    name: Optional[str] = None
    baseUrl: Optional[str] = None  # noqa: N815 — camelCase 对齐前端
    apiKey: Optional[str] = None  # noqa: N815
    # protocol 的最终枚举校验由 route handler 调用 canonicalizer 完成，确保
    # Pydantic 自动错误不会把用户输入值（可能是 secret-like token）回显。
    protocol: Optional[str] = None  # noqa: N815
    modelId: Optional[str] = None  # noqa: N815
    localModelPath: Optional[str] = None  # noqa: N815
    discoveredModels: Optional[List[dict]] = None  # noqa: N815
    lastDiscoveredAt: Optional[int] = None  # noqa: N815
    # 2026-11-03: 思考过程参数 —— per-endpoint 配置, 前端读到后放进 ChatConfig
    # 随聊天请求透传上游 LLM。值域校验下沉到 canonicalizer
    # (validate_reasoning_effort / validate_thinking_budget)。
    reasoningEffort: Optional[str] = None  # noqa: N815
    thinkingBudget: Optional[int] = None  # noqa: N815
    # 2026-09-18 (端点限额): 可选 {dailyTokens, monthlyBudgetUsd};
    # 值校验下沉到 canonicalizer validate_quota.
    quota: Optional[dict] = None
    # 2026-11-26: 故障转移优先级（1 = 最高）。值校验下沉到 canonicalizer。
    priority: Optional[int] = None  # noqa: N815


# --------------------------------------------------------------------------
# SettingsPayload — Task 1 round 1: 顶层 settings PUT body, 用 List[EndpointPayload].
# --------------------------------------------------------------------------

class SettingsPayload(BaseModel):
    """Hex / legacy 路径的 PUT /settings 请求体 (共享).

    ``endpoints`` 使用 ``List[EndpointPayload]`` 而不是 ``List[dict]``,
    让 shared contract 在 Pydantic 1/2 中都保持显式。
    """

    class Config:  # noqa: D401 — Pydantic 1/2 双兼容
        extra = "forbid"

    # ----- AppSettings 顶层字段 (与 types.ts:AppSettings 同步) -----
    streaming: Optional[bool] = None
    autoMemory: Optional[bool] = None  # noqa: N815
    confirmDelete: Optional[bool] = None  # noqa: N815
    # Task 1 round 1: 强类型而非 List[dict]
    endpoints: Optional[List[EndpointPayload]] = None
    modelSelections: Optional[dict] = None  # noqa: N815
    maxContext: Optional[int] = None  # noqa: N815
    autoContext: Optional[bool] = None  # noqa: N815
    # ----- 输出长度 (2026-10-28) -----
    # LLM 单次回答最大生成 token 数；None = 使用 4096 默认。有效范围 512–32768。
    # 覆盖 LLMConfig.max_tokens 默认值；聊天链路按优先级：
    # ChatRequest.max_tokens > profile.model_config.max_tokens > maxOutputTokens > 4096
    maxOutputTokens: Optional[int] = None  # noqa: N815
    temperature: Optional[float] = None
    # Task 1 (2026-08-23): IANA timezone 字符串 — 校验下沉到 canonicalizer.
    timezone: Optional[str] = None
    # 日志时区 (2026-09-17): 控制日志时间戳使用的时区.
    # 'UTC' | 'local' | IANA 时区字符串.
    logTimezone: Optional[str] = None  # noqa: N815
    wiki: Optional[dict] = None
    version: Optional[str] = None
    orch: Optional[dict] = None

    # ----- LLM 重试配置 (2026-10-13) -----
    # 最大尝试次数（含首次请求）；0 或 1 = 禁用自动重试
    llmRetryMaxAttempts: Optional[int] = None  # noqa: N815
    # 退避基数（秒）：第一次重试前的等待时间
    llmRetryBaseDelayS: Optional[float] = None  # noqa: N815
    # 最大退避时间（秒）：单次等待上限
    llmRetryMaxDelayS: Optional[float] = None  # noqa: N815
    # 自动重试总时长预算（秒）：0 = 不限；默认 180。UI 可配置，函数式读取。
    llmRetryTotalBudgetS: Optional[int] = None  # noqa: N815
    # 2026-12-22: 额外可重试 HTTP 状态码（默认 [403]）；除内置可重试类型外，
    # 命中这些状态码的通用 UNKNOWN 错误也自动重试。取值校验在 canonicalizer。
    llmRetryStatusCodes: Optional[List[int]] = None  # noqa: N815

    # ----- 整轮任务 wall-clock 上限 (2026-10-22) -----
    # 0 = 不限；正值单位秒；UI 改后立即生效（函数式读取）
    llmTotalTimeoutS: Optional[int] = None  # noqa: N815

    # ----- LLM 代理上游超时 (2026-10-28) -----
    # 秒；代理转发上游模型时的 httpx read 超时。有效范围 5–1800，默认 60。
    llmProxyTimeoutS: Optional[int] = None  # noqa: N815

    # Task 9: 智能路由模式 {'mode': 'auto' | 'manual'}; 缺省 = manual (现行为).
    routing: Optional[dict] = None

    # ----- 会话标题专用模型 (2026-10-27) -----
    # 模型 id 字符串；留空表示回退到聊天模型。后端 title_generator 读取。
    titleModelId: Optional[str] = None  # noqa: N815

    # ----- 端点故障转移 (2026-11-26) -----
    # 子键: enabled / probeIntervalMs / cooldownMs / consecutiveFailThreshold。
    # 白名单与值域校验下沉到 canonicalizer validate_settings_shape。
    failover: Optional[dict] = None

    # ----- Legacy fields (兼容旧客户端, 不写入存储) -----
    api_base_url: Optional[str] = None
    api_key: Optional[str] = None  # noqa: S105 — 字段名占位; 不存储
    model: Optional[str] = None


# --------------------------------------------------------------------------
# LegacySettingsPayload — legacy 路径用, ``extra="allow"`` 兼容旧客户端.
# --------------------------------------------------------------------------

class LegacySettingsPayload(BaseModel):
    """Legacy 路径的 PUT /settings 请求体 (``extra="allow"`` 兼容旧客户端).

    ``extra = "allow"`` intentionally preserves unknown endpoint keys until the
    canonicalizer runs. The canonicalizer owns the legacy contract and translates
    unknown nested keys to the endpoint's historical HTTP 400 response instead of
    Pydantic's pre-handler 422. This is required for legacy clients and the hex
    route's existing schema-drift diagnostics.

    ``endpoints`` remains ``List[EndpointPayload]`` for the shared typed contract.
    """

    class Config:  # noqa: D401 — Pydantic 1/2 双兼容
        extra = "allow"

    # ----- AppSettings 顶层字段 (与 types.ts:AppSettings 同步) -----
    streaming: Optional[bool] = None
    autoMemory: Optional[bool] = None  # noqa: N815
    confirmDelete: Optional[bool] = None  # noqa: N815
    # Task 1 round 1: 强类型而非 List[dict]
    endpoints: Optional[List[EndpointPayload]] = None
    modelSelections: Optional[dict] = None  # noqa: N815
    maxContext: Optional[int] = None  # noqa: N815
    autoContext: Optional[bool] = None  # noqa: N815
    # ----- 输出长度 (2026-10-28) -----
    # LLM 单次回答最大生成 token 数；None = 使用 4096 默认。有效范围 512–32768。
    # 覆盖 LLMConfig.max_tokens 默认值；聊天链路按优先级：
    # ChatRequest.max_tokens > profile.model_config.max_tokens > maxOutputTokens > 4096
    maxOutputTokens: Optional[int] = None  # noqa: N815
    temperature: Optional[float] = None
    # Task 1 (2026-08-23): IANA timezone 字符串 — 校验下沉到 canonicalizer.
    timezone: Optional[str] = None
    # 日志时区 (2026-09-17): 控制日志时间戳使用的时区.
    # 'UTC' | 'local' | IANA 时区字符串.
    logTimezone: Optional[str] = None  # noqa: N815
    wiki: Optional[dict] = None
    version: Optional[str] = None
    orch: Optional[dict] = None

    # ----- LLM 重试配置 (2026-10-13) -----
    # 最大尝试次数（含首次请求）；0 或 1 = 禁用自动重试
    llmRetryMaxAttempts: Optional[int] = None  # noqa: N815
    # 退避基数（秒）：第一次重试前的等待时间
    llmRetryBaseDelayS: Optional[float] = None  # noqa: N815
    # 最大退避时间（秒）：单次等待上限
    llmRetryMaxDelayS: Optional[float] = None  # noqa: N815
    # 自动重试总时长预算（秒）：0 = 不限；默认 180。UI 可配置，函数式读取。
    llmRetryTotalBudgetS: Optional[int] = None  # noqa: N815
    # 2026-12-22: 额外可重试 HTTP 状态码（默认 [403]）；除内置可重试类型外，
    # 命中这些状态码的通用 UNKNOWN 错误也自动重试。取值校验在 canonicalizer。
    llmRetryStatusCodes: Optional[List[int]] = None  # noqa: N815

    # ----- 整轮任务 wall-clock 上限 (2026-10-22) -----
    # 0 = 不限；正值单位秒；UI 改后立即生效（函数式读取）
    llmTotalTimeoutS: Optional[int] = None  # noqa: N815

    # ----- LLM 代理上游超时 (2026-10-28) -----
    # 秒；代理转发上游模型时的 httpx read 超时。有效范围 5–1800，默认 60。
    llmProxyTimeoutS: Optional[int] = None  # noqa: N815

    # Task 9: 智能路由模式 {'mode': 'auto' | 'manual'}; 缺省 = manual (现行为).
    routing: Optional[dict] = None

    # ----- 会话标题专用模型 (2026-10-27) -----
    # 模型 id 字符串；留空表示回退到聊天模型。后端 title_generator 读取。
    titleModelId: Optional[str] = None  # noqa: N815

    # ----- 端点故障转移 (2026-11-26) -----
    # 子键: enabled / probeIntervalMs / cooldownMs / consecutiveFailThreshold。
    # 白名单与值域校验下沉到 canonicalizer validate_settings_shape。
    failover: Optional[dict] = None

    # ----- Legacy fields (deprecated, 兼容旧客户端, 不写入存储) -----
    api_base_url: Optional[str] = None
    api_key: Optional[str] = None  # noqa: S105 — 字段名占位; 不存储
    model: Optional[str] = None

