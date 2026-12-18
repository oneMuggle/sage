"""
LLM factory for the orchestration layer.

Builds an ``LLMClient`` from the user's persisted endpoint configuration
(``app_settings`` in the preferences table), following the same pattern as
``backend/scheduler/evolution.py``: callers accept an *injected* client and
fall back to a settings-derived default when none is provided.

Resolution order for the endpoint:

1. ``modelSelections.chatModel.{endpointId, modelId}`` — the endpoint the
   user selected for chat, with the selected model.
2. The first endpoint in ``endpoints`` that carries a non-empty ``apiKey``,
   with its first discovered model (if any).

If no usable endpoint exists (no settings / no endpoints / no apiKey), the
factory returns ``None`` and callers degrade gracefully (single-task
planner fallback, clean ``ToolResult`` error for the agent tool).

All functions are defensive: any settings corruption (non-dict payloads,
missing keys, snake_case residue) yields ``None`` rather than raising.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

from backend.routing.routing_engine import RoutingEngine

logger = logging.getLogger(__name__)

# Default model when an endpoint has no discovered models recorded.
DEFAULT_MODEL = "gpt-3.5-turbo"


def load_llm_config_from_settings() -> Optional[Dict[str, Any]]:
    """Resolve an ``LLMConfig``-compatible dict from persisted app_settings.

    Returns:
        A dict suitable for ``LLMConfig(**cfg)`` (provider/api_key/base_url/
        model/temperature), or ``None`` when no usable endpoint is configured.
    """
    try:
        from backend.data.settings_canonicalizer import to_camel
        from backend.data.settings_repo import SettingsRepository

        raw = SettingsRepository().get_json("app_settings")
    except Exception as exc:  # DB unavailable / corrupted — degrade
        logger.warning("llm_factory: failed to read app_settings: %s", exc)
        return None

    if not isinstance(raw, dict):
        return None

    # Normalize legacy snake_case residue to camelCase before reading.
    settings = to_camel(raw)

    endpoints = settings.get("endpoints") or []
    if not isinstance(endpoints, list) or not endpoints:
        return None

    selections = settings.get("modelSelections") or {}
    chat_selection = selections.get("chatModel") if isinstance(selections, dict) else None

    endpoint = None
    model_id = None
    if isinstance(chat_selection, dict) and chat_selection.get("endpointId"):
        endpoint = next(
            (
                ep
                for ep in endpoints
                if isinstance(ep, dict) and ep.get("id") == chat_selection.get("endpointId")
            ),
            None,
        )
        model_id = chat_selection.get("modelId") or None

    # Fallback: first endpoint with a usable apiKey.
    if endpoint is None:
        endpoint = next(
            (ep for ep in endpoints if isinstance(ep, dict) and ep.get("apiKey")),
            None,
        )

    if (
        not isinstance(endpoint, dict)
        or (endpoint.get("protocol") or "openai-compatible") not in _SUPPORTED_PROTOCOLS
        or (not endpoint.get("apiKey") and endpoint.get("protocol") not in {"ollama", "openai-compatible"})
        or not endpoint.get("baseUrl")
    ):
        return None

    if not model_id:
        discovered = endpoint.get("discoveredModels") or []
        if isinstance(discovered, list) and discovered and isinstance(discovered[0], dict):
            model_id = discovered[0].get("id")
    if not model_id:
        model_id = DEFAULT_MODEL

    result = {
        "provider": "custom",
        # ollama / 本地 openai-compatible 端点可以没有 apiKey（上方守卫允许）,
        # 直接下标会在启动期抛 KeyError 让后端起不来。
        "api_key": endpoint.get("apiKey") or "",
        "base_url": endpoint["baseUrl"],
        "model": model_id,
        "temperature": 0.3,
    }
    # Task 5: include endpoint_id for usage attribution
    ep_id = endpoint.get("id")
    if isinstance(ep_id, str) and ep_id.strip():
        result["endpoint_id"] = ep_id
    # 2026-10-28: 输出长度 — 读全局设置 maxOutputTokens，覆盖 LLMConfig 默认 4096。
    # 缺失/非法时不写入，留 LLMConfig 默认值；有效范围 512–32768，越界夹紧。
    max_output = _clamp_max_output_tokens(settings.get("maxOutputTokens"))
    if max_output is not None:
        result["max_tokens"] = max_output
    return result


#: 单次回答的最大输出 token 上限区间（与前端 ModelsTab 输入框一致）
MIN_MAX_OUTPUT_TOKENS = 512
MAX_MAX_OUTPUT_TOKENS = 32768

#: ``profile.model_config.max_tokens`` 的种子默认值 —— 与 ``AgentModelConfig``
#: 默认一致，无法区分「用户有意设置」与「建号默认」，统一视为未设置。
_PROFILE_MAX_TOKENS_PLACEHOLDER = 4096


def _clamp_max_output_tokens(value: Any) -> Optional[int]:
    """把候选输出上限夹紧到 [512, 32768]；非正整数 / 非 int 返回 None。"""
    # bool 是 int 子类，显式排除 True/False
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return max(MIN_MAX_OUTPUT_TOKENS, min(value, MAX_MAX_OUTPUT_TOKENS))


def load_max_output_tokens_from_settings() -> Optional[int]:
    """读取全局设置 ``maxOutputTokens``；缺失 / 非法 / DB 不可用 → None。

    None 表示调用方沿用 ``LLMConfig.max_tokens`` 默认值（4096）。
    """
    try:
        from backend.data.settings_canonicalizer import to_camel
        from backend.data.settings_repo import SettingsRepository

        raw = SettingsRepository().get_json("app_settings")
    except Exception as exc:  # DB unavailable / corrupted — degrade
        logger.warning("llm_factory: failed to read maxOutputTokens: %s", exc)
        return None
    if not isinstance(raw, dict):
        return None
    return _clamp_max_output_tokens(to_camel(raw).get("maxOutputTokens"))


def resolve_max_output_tokens(
    profile_max_tokens: Optional[int] = None,
    request_max_tokens: Optional[int] = None,
) -> Optional[int]:
    """解析聊天链路的输出上限，优先级：request > profile > 全局设置。

    ``profile_max_tokens`` 等于占位默认 4096 时视为未设置，让全局设置生效。
    返回 None 表示三者都未提供，调用方沿用 LLMConfig 默认 4096。
    """
    resolved = _clamp_max_output_tokens(request_max_tokens)
    if resolved is not None:
        return resolved
    profile_value = _clamp_max_output_tokens(profile_max_tokens)
    if profile_value is not None and profile_value != _PROFILE_MAX_TOKENS_PLACEHOLDER:
        return profile_value
    return load_max_output_tokens_from_settings()


def _endpoint_has_required_api_key(
    endpoint: Dict[str, Any], *, protocol: Optional[str] = None
) -> bool:
    """Return whether an endpoint satisfies its protocol's auth contract."""
    endpoint_protocol = protocol or endpoint.get("protocol") or "openai-compatible"
    if endpoint_protocol in {"ollama", "openai-compatible"}:
        return True
    return bool(endpoint.get("apiKey"))


_SUPPORTED_PROTOCOLS = frozenset({"anthropic", "gemini", "ollama", "openai-compatible"})


def resolve_model_from_settings() -> Optional[str]:  # noqa: PLR0911
    """Resolve the selected model, falling back to the endpoint's discovered model.

    The endpoint and model are resolved together so callers cannot submit a
    model selected from another endpoint. Unknown protocols fail closed rather
    than being treated as OpenAI-compatible.

    L3 (P8): 原 "构造 ProviderClient 再取 model" 的实现已删除（该家族未接
    入生产装配），本函数直接解析模型名；协议校验退化为白名单成员检查。
    """
    try:
        from backend.data.settings_canonicalizer import to_camel
        from backend.data.settings_repo import SettingsRepository

        raw = SettingsRepository().get_json("app_settings")
        if not isinstance(raw, dict):
            return None
        settings = to_camel(raw)
        endpoints = settings.get("endpoints") or []
        if not isinstance(endpoints, list):
            return None
        selections = settings.get("modelSelections") or {}
        selection = selections.get("chatModel") if isinstance(selections, dict) else None
        selection = selection if isinstance(selection, dict) else {}
        # 无 endpointId 的纯 modelId 选择 (注入/测试场景) 直接采纳,
        # 不要求 endpoints 存在 (原 resolve_model_from_settings 的语义)。
        if not selection.get("endpointId"):
            model = selection.get("modelId")
            if isinstance(model, str) and model.strip():
                return model.strip()
        endpoint_id = selection.get("endpointId")
        endpoint = next(
            (ep for ep in endpoints if isinstance(ep, dict) and endpoint_id and ep.get("id") == endpoint_id),
            None,
        )
        if endpoint_id and endpoint is None:
            return None
        if endpoint is None:
            endpoint = next(
                (
                    ep for ep in endpoints
                    if isinstance(ep, dict)
                    and (ep.get("protocol") or "openai-compatible") in _SUPPORTED_PROTOCOLS
                    and ep.get("baseUrl")
                    and _endpoint_has_required_api_key(ep)
                ),
                None,
            )
        if not isinstance(endpoint, dict) or not endpoint.get("baseUrl"):
            return None

        protocol = endpoint.get("protocol") or "openai-compatible"
        if protocol not in _SUPPORTED_PROTOCOLS or not _endpoint_has_required_api_key(
            endpoint, protocol=protocol
        ):
            return None
        discovered = endpoint.get("discoveredModels") or []
        discovered_model = (
            discovered[0].get("id")
            if isinstance(discovered, list)
            and discovered
            and isinstance(discovered[0], dict)
            else None
        )
        model = selection.get("modelId") or discovered_model
        if not isinstance(model, str) or not model.strip():
            return None
        return model.strip()
    except Exception as exc:
        logger.warning("llm_factory: failed to resolve selected model: %s", exc)
        return None


def build_llm_client_from_settings() -> Optional[Any]:
    """Build an ``LLMClient`` from persisted settings, or ``None``.

    Never raises — construction failures are logged and return ``None`` so
    callers can degrade (planner falls back to single-task decomposition).
    """
    cfg = load_llm_config_from_settings()
    if cfg is None:
        return None
    try:
        from backend.core.legacy.llm_client import LLMClient, LLMConfig

        return LLMClient(LLMConfig(**cfg))
    except Exception as exc:
        logger.warning("llm_factory: failed to build LLMClient: %s", exc)
        return None


def _apply_utility_overrides(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """为规划前哨小任务关掉思考（不改动入参）。"""
    out = dict(cfg)
    out["reasoning_effort"] = "low"
    out["thinking_budget"] = 0
    return out


def build_utility_llm_client(
    task_type: Optional[str] = None,
    required_capabilities: Optional[List[str]] = None,
) -> Optional[Any]:
    """构建规划前哨（模式/复杂度分类、澄清）专用客户端。

    与 ``build_llm_client_from_settings`` 的差异：
    1. 应用按用途路由（仅在传入 task_type 且 routing.mode == "auto" 时生效）；
       ``required_capabilities`` 透传给模型目录路由做能力过滤（如侦察要求
       ``tool_use``；无匹配时 fail-safe 保持原模型）；
    2. 默认关思考 —— 二分类/澄清无需长推理，可省数十秒。
    """
    cfg = load_llm_config_from_settings()
    if cfg is None:
        return None
    try:
        if task_type:
            cfg = apply_auto_routing_overlay(
                cfg,
                task_type=task_type,
                required_capabilities=required_capabilities,
            )
        from backend.core.legacy.llm_client import LLMClient, LLMConfig

        return LLMClient(LLMConfig(**_apply_utility_overrides(cfg)))
    except Exception as exc:  # noqa: BLE001 — 构造失败按无配置降级
        logger.warning("llm_factory: failed to build utility LLMClient: %s", exc)
        return None


async def complete_utility(
    prompt: str,
    *,
    task_type: str = "classification",
    llm_client: Any = None,
) -> str:
    """前哨小任务统一入口：注入优先，否则 utility 客户端。

    未注入时若调用失败，回退一次"不带思考参数"的普通客户端 —— 覆盖
    上游拒绝 ``reasoning_effort`` 的兼容场景。注入客户端失败直接上抛，
    避免测试/调用方被双重请求。
    """
    client = llm_client if llm_client is not None else build_utility_llm_client(task_type)
    if client is None:
        raise RuntimeError("no usable LLM endpoint configured")
    try:
        return await client.complete(prompt)
    except Exception as exc:  # noqa: BLE001 — 任何异常都做一次无思考参数的回退；最多多一次请求
        if llm_client is not None:
            raise
        logger.warning(
            "llm_factory: utility LLM call failed, retrying without thinking overrides: %s",
            exc,
        )
        fallback = build_llm_client_from_settings()
        if fallback is None:
            raise
        return await fallback.complete(prompt)


async def complete_with_plain_fallback(
    prompt: str,
    *,
    client: Optional[Any] = None,
    task_type: str = "classification",
) -> str:
    """调用 ``client``（缺省为 utility 客户端），失败时回退无思考参数普通客户端。

    与 ``complete_utility`` 的差异：即使注入了 ``client``，这里也会在失败后
    回退一次 ``build_llm_client_from_settings()`` 构建的普通客户端 —— 覆盖
    上游拒绝 ``reasoning_effort``/``thinking_budget`` 的兼容场景。供需要
    显式传入（可能带思考参数）客户端的调用方使用：首个客户端失败时仍能
    降级到不带思考参数的请求，而不是把整步判定直接判死。

    两者都不可用 / 都失败时上抛原始异常，由调用方既有降级逻辑收口。
    """
    primary = client or build_utility_llm_client(task_type)
    if primary is None:
        raise RuntimeError("no usable LLM endpoint configured")
    try:
        return await primary.complete(prompt)
    except Exception as exc:  # noqa: BLE001 — 任何异常都尝试一次无思考参数回退
        fallback = build_llm_client_from_settings()
        if fallback is None or fallback is primary:
            raise
        logger.warning(
            "llm_factory: LLM call failed, retrying without thinking overrides: %s",
            exc,
        )
        return await fallback.complete(prompt)


def build_httpx_adapter_from_settings() -> Optional[Any]:
    """Build an ``HttpxLLMAdapter`` bound to the persisted endpoint, or ``None``.

    ``None`` means "no usable endpoint configured" — callers pass it straight
    to ``MemoryExtractor``, which then degrades to keyword extraction without
    touching the network. Returning a default-configured adapter instead (the
    old behaviour) made background memory extraction hit an unreachable
    ``api.openai.com`` with an empty key and stall for minutes.
    """
    try:
        cfg = load_llm_config_from_settings()
        if cfg is None:
            return None
        from backend.adapters.out.llm.httpx_adapter import HttpxLLMAdapter

        return HttpxLLMAdapter(**cfg)
    except Exception as exc:
        # 解析设置失败不应拖垮启动期（lifespan 里同步调用）。
        logger.warning("llm_factory: failed to build HttpxLLMAdapter: %s", exc)
        return None


# ---------------------------------------------------------------------------
# G5 会话级模型覆盖（2026-09-06 对标增强 Phase-2，docs/plans §2.1）
# ---------------------------------------------------------------------------

#: preferences KV key：{session_id: model_id} 的 JSON 映射（会话 → 模型）。
#: 用户在某个会话里切换模型后，该会话固定用选定模型，不影响其他会话。
SESSION_MODEL_OVERRIDES_KEY = "session_model_overrides"

#: profile.model_config.model 的种子默认占位值 —— 无法区分"用户有意设置"
#: 与"create_default_agents 的默认"，统一视为未设置，不参与路由。
_PROFILE_MODEL_PLACEHOLDERS = frozenset(
    {"gpt-4", "gpt-3.5-turbo", "gpt-4-turbo-preview"}
)


def load_session_model_overrides() -> Dict[str, str]:
    """读取会话 → 模型覆盖映射；任何失败返回空 dict（fail-safe）。"""
    try:
        from backend.data.settings_repo import SettingsRepository

        raw = SettingsRepository().get_json(SESSION_MODEL_OVERRIDES_KEY)
    except Exception as exc:  # DB unavailable — degrade
        logger.warning("llm_factory: failed to read session model overrides: %s", exc)
        return {}
    if not isinstance(raw, dict):
        return {}
    # 只保留非空 str→非空 str；畸形条目静默丢弃而非整体失败
    return {
        sid: model
        for sid, model in raw.items()
        if isinstance(sid, str) and sid.strip()
        and isinstance(model, str) and model.strip()
    }


def find_endpoint_for_model(model_id: str) -> Optional[Dict[str, Any]]:
    """在 ``app_settings.endpoints`` 中查找拥有指定模型的端点。

    返回端点 dict（camelCase 键），或 ``None``（找不到 / 设置不可用）。
    同一模型出现在多个端点时，优先选择有 apiKey 的端点。

    2026-11-15: 修复会话模型覆盖路由失配 —— 当会话切换到不同端点的模型时，
    必须同时切换端点凭据，否则请求会打到错误的上游（HTTP 502）。
    """
    try:
        from backend.data.settings_canonicalizer import to_camel
        from backend.data.settings_repo import SettingsRepository

        raw = SettingsRepository().get_json("app_settings")
    except Exception as exc:
        logger.debug("find_endpoint_for_model: settings unavailable: %s", exc)
        return None
    if not isinstance(raw, dict):
        return None
    settings = to_camel(raw)
    endpoints = settings.get("endpoints") or []
    if not isinstance(endpoints, list):
        return None
    candidates: List[Dict[str, Any]] = []
    for ep in endpoints:
        if not isinstance(ep, dict):
            continue
        discovered = ep.get("discoveredModels") or []
        if not isinstance(discovered, list):
            continue
        for m in discovered:
            if isinstance(m, dict) and m.get("id") == model_id:
                candidates.append(ep)
                break
    if not candidates:
        return None
    for ep in candidates:
        if ep.get("apiKey"):
            return ep
    return candidates[0]


def _protocol_to_provider(protocol: str) -> str:
    """端点协议 → LLMConfig.provider（与 load_llm_config_for_chat 的历史映射一致）。"""
    return (
        "ollama"
        if protocol == "ollama"
        else "anthropic"
        if protocol == "anthropic"
        else "gemini"
        if protocol == "gemini"
        else "custom"
    )


def _resolve_hop_model(endpoint: Dict[str, Any], current_model: Optional[str]) -> Optional[str]:
    """目标端点的模型：同名优先 → modelId → 第一个发现模型 → None（跳过）。"""
    discovered = endpoint.get("discoveredModels") or []
    if current_model and isinstance(discovered, list):
        for model in discovered:
            if isinstance(model, dict) and model.get("id") == current_model:
                return current_model
    model_id = endpoint.get("modelId")
    if isinstance(model_id, str) and model_id.strip():
        return model_id.strip()
    if isinstance(discovered, list) and discovered and isinstance(discovered[0], dict):
        first = discovered[0].get("id")
        if isinstance(first, str) and first.strip():
            return first.strip()
    return None


def build_endpoint_chain(
    endpoints: List[Dict[str, Any]],
    *,
    primary_endpoint_id: Optional[str],
    primary_model: Optional[str],
    fallback_model: Optional[str] = None,
    health: Optional[Any] = None,
) -> List[Any]:
    """按优先级构建故障转移链（``EndpointHop`` 列表）。

    排序：可用端点 → 主端点（可用时）→ 优先级升序 → 原数组顺序；
    冷却期内的 failed 端点排到最后作为兜底。无模型可解析的端点跳过。
    """
    from backend.core.legacy.llm_client import EndpointHop

    if health is None:
        from backend.services.endpoint_health import get_health_registry

        health = get_health_registry()

    candidates: List[Tuple[Tuple[int, int, int, int], Dict[str, Any], str, bool, str, Any]] = []
    for index, ep in enumerate(endpoints or []):
        if not isinstance(ep, dict):
            continue
        protocol = ep.get("protocol") or "openai-compatible"
        if protocol not in _SUPPORTED_PROTOCOLS or not ep.get("baseUrl"):
            continue
        if not _endpoint_has_required_api_key(ep, protocol=protocol):
            continue
        model = _resolve_hop_model(ep, primary_model)
        if not model:
            continue
        endpoint_id = ep.get("id")
        is_primary = bool(primary_endpoint_id) and endpoint_id == primary_endpoint_id
        available = health.is_available(endpoint_id)
        priority = ep.get("priority")
        priority_key = (
            priority
            if isinstance(priority, int) and not isinstance(priority, bool) and priority > 0
            else 10**6
        )
        sort_key = (0 if available else 1, 0 if is_primary else 1, priority_key, index)
        candidates.append((sort_key, ep, model, is_primary, protocol, endpoint_id))

    candidates.sort(key=lambda item: item[0])
    chain = []
    for _key, ep, model, is_primary, protocol, endpoint_id in candidates:
        chain.append(
            EndpointHop(
                endpoint_id=endpoint_id if isinstance(endpoint_id, str) else None,
                endpoint_name=ep.get("name") if isinstance(ep.get("name"), str) else None,
                base_url=ep["baseUrl"],
                api_key=ep.get("apiKey") or "",
                provider=_protocol_to_provider(protocol),
                model=model,
                fallback_model=fallback_model if is_primary else None,
                reasoning_effort=ep.get("reasoningEffort"),
                thinking_budget=ep.get("thinkingBudget"),
            )
        )
    return chain


def attach_endpoint_chain(cfg: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """failover 开启且有效端点 > 1 时，把 ``endpoint_chain`` 注入 cfg。

    任何异常（设置损坏/DB 不可用）都原样返回 cfg，保证聊天不受影响。
    """
    if not isinstance(cfg, dict):
        return cfg
    try:
        from backend.data.settings_canonicalizer import to_camel
        from backend.data.settings_repo import SettingsRepository
        from backend.services.endpoint_health import get_health_registry, load_failover_config

        if not load_failover_config().enabled:
            return cfg
        raw = SettingsRepository().get_json("app_settings")
        settings = to_camel(raw) if isinstance(raw, dict) else {}
        # fallback_model 偏好由调用方（如流式 producer）在 load 之后注入；
        # 构链发生在 load 内，需要自行兜底读取（仅接受非空字符串）。
        fallback_model = cfg.get("fallback_model")
        if not isinstance(fallback_model, str) or not fallback_model.strip():
            try:
                pref = SettingsRepository().get("fallback_model")
            except Exception:  # noqa: BLE001 — 偏好读取失败不阻断构链
                pref = None
            fallback_model = pref if isinstance(pref, str) and pref.strip() else None
        chain = build_endpoint_chain(
            settings.get("endpoints") or [],
            primary_endpoint_id=cfg.get("endpoint_id"),
            primary_model=cfg.get("model"),
            fallback_model=fallback_model,
            health=get_health_registry(),
        )
        if len(chain) <= 1:
            return cfg
        return {**cfg, "endpoint_chain": chain}
    except Exception as exc:  # noqa: BLE001 — failover 是可选增强，失败即降级
        logger.debug("llm_factory: endpoint chain unavailable: %s", exc)
        return cfg


def resolve_chat_model(
    session_id: Optional[str], profile_model: Optional[str] = None
) -> Optional[str]:
    """按「会话覆盖 > profile 声明（非占位）」解析模型；都不命中返回 None。

    返回 None 表示沿用全局选择（app_settings.modelSelections）——
    调用方据此不覆盖 load_llm_config_from_settings 的结果。
    """
    if session_id:
        override = load_session_model_overrides().get(session_id)
        if override:
            return override
    if (
        isinstance(profile_model, str)
        and profile_model.strip()
        and profile_model not in _PROFILE_MODEL_PLACEHOLDERS
    ):
        return profile_model.strip()
    return None


# ---------------------------------------------------------------------------
# Task 9: auto-routing activation (settings key ``routing.mode``)
# ---------------------------------------------------------------------------

_ROUTING_AUTO = "auto"
_DEFAULT_CHAT_CONTEXT = 4096


def load_routing_config() -> Tuple[str, int]:
    """Return ``(mode, context_length)`` from app_settings.

    Fail-safe: any read error, non-dict payload, or unknown mode yields
    ``("manual", 4096)`` so callers keep the settings-derived model.
    """
    try:
        from backend.data.settings_canonicalizer import to_camel
        from backend.data.settings_repo import SettingsRepository

        raw = SettingsRepository().get_json("app_settings")
        if not isinstance(raw, dict):
            return "manual", _DEFAULT_CHAT_CONTEXT
        settings = to_camel(raw)
        routing = settings.get("routing")
        mode = routing.get("mode") if isinstance(routing, dict) else None
        mode = _ROUTING_AUTO if mode == _ROUTING_AUTO else "manual"
        max_context = settings.get("maxContext")
        if isinstance(max_context, bool) or not isinstance(max_context, int) or max_context <= 0:
            max_context = _DEFAULT_CHAT_CONTEXT
        return mode, max_context
    except Exception as exc:  # fail-safe: routing is optional
        logger.debug("llm_factory: routing config unavailable (%s); manual", exc)
        return "manual", _DEFAULT_CHAT_CONTEXT


def apply_auto_routing_overlay(
    cfg: Optional[Dict[str, Any]],
    task_type: Optional[str] = None,
    session_id: Optional[str] = None,
    profile_model: Optional[str] = None,
    required_capabilities: Optional[List[str]] = None,
) -> Optional[Dict[str, Any]]:
    """In auto mode, replace ``cfg['model']`` with the catalog-routed model.

    Returns ``cfg`` unchanged when: not a dict, mode is manual, the user made an
    explicit pick (session override / profile model — R23), or routing yields
    nothing (including when ``required_capabilities`` filters out every model —
    the routing engine's ValueError is swallowed by the fail-safe resolver).
    Selection is scoped to ``cfg['endpoint_id']`` so the model keeps that
    endpoint's credentials (Task 5 rationale).
    """
    if not isinstance(cfg, dict):
        return cfg
    mode, context_length = load_routing_config()
    if mode != _ROUTING_AUTO:
        return cfg
    if resolve_chat_model(session_id, profile_model):
        return cfg
    # Endpoint coupling: the model must come from the endpoint whose api_key /
    # base_url this cfg carries. Without a resolved endpoint id the engine would
    # search the whole catalog and could pair a foreign model with these
    # credentials — skip routing instead (R11).
    endpoint_id = cfg.get("endpoint_id")
    if not isinstance(endpoint_id, str) or not endpoint_id.strip():
        return cfg
    route_kwargs: Dict[str, Any] = {
        "task_type": task_type or "chat",
        "context_length": context_length,
        "endpoint_id": endpoint_id,
    }
    # 仅当调用方声明能力需求时才传 —— 未声明路径的调用参数与旧契约逐字一致。
    if required_capabilities:
        route_kwargs["required_capabilities"] = required_capabilities
    routed = resolve_routed_chat_model(**route_kwargs)
    if not routed:
        return cfg
    return {**cfg, "model": routed}


def load_llm_config_for_chat(
    session_id: Optional[str] = None,
    profile_model: Optional[str] = None,
    profile_max_tokens: Optional[int] = None,
    task_type: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """全局端点配置 + 会话/profile 模型覆盖 → LLMConfig 兼容 dict。

    端点（api_key/base_url/provider）默认取全局选择。当会话/ profile 覆盖的
    模型属于不同端点时，自动切换到该端点的凭据（2026-11-15 修复）。无可用端点
    → None（调用方降级）。

    2026-10-28: 新增 ``profile_max_tokens`` 兜底 —— 当 agent profile 显式设置了
    ``model_config.max_tokens``（且非默认 4096）时，用它覆盖全局设置值。优先级：
    ChatRequest.max_tokens（调用方单独合并）> profile_max_tokens > maxOutputTokens > 4096。
    任务 9：``routing.mode == "auto"`` 时再叠加目录路由（显式选择优先）。
    """
    base = load_llm_config_from_settings()
    if base is None:
        return None
    merged = dict(base)
    override = resolve_chat_model(session_id, profile_model)
    if override and override != merged.get("model"):
        # 2026-11-15: 会话覆盖的模型可能属于不同端点。必须切换凭据，
        # 否则请求会打到错误的上游（HTTP 502）。
        owning_endpoint = find_endpoint_for_model(override)
        if owning_endpoint is not None:
            current_ep_id = merged.get("endpoint_id")
            new_ep_id = owning_endpoint.get("id")
            if new_ep_id and new_ep_id != current_ep_id:
                logger.info(
                    "llm_factory: session model '%s' belongs to endpoint '%s' "
                    "(was '%s'); switching credentials",
                    override,
                    new_ep_id[:8] if new_ep_id else "?",
                    current_ep_id[:8] if current_ep_id else "?",
                )
                merged["api_key"] = owning_endpoint.get("apiKey") or ""
                merged["base_url"] = owning_endpoint["baseUrl"]
                merged["endpoint_id"] = new_ep_id
                protocol = owning_endpoint.get("protocol") or "openai-compatible"
                merged["provider"] = (
                    "ollama" if protocol == "ollama"
                    else "anthropic" if protocol == "anthropic"
                    else "gemini" if protocol == "gemini"
                    else "custom"
                )
        merged["model"] = override
    # profile max_tokens 作为次高优先级（在 ChatRequest 之上、全局设置之下）。
    # base 已带全局 maxOutputTokens，仅在 profile 有「非占位」显式值时覆盖。
    profile_value = _clamp_max_output_tokens(profile_max_tokens)
    if profile_value is not None and profile_value != _PROFILE_MAX_TOKENS_PLACEHOLDER:
        merged["max_tokens"] = profile_value
    merged = apply_auto_routing_overlay(
        merged, task_type=task_type, session_id=session_id, profile_model=profile_model
    )
    # 2026-11-26: failover 开启时附加优先级端点链（关闭时原样返回）。
    return attach_endpoint_chain(merged)


# ---------------------------------------------------------------------------
# Task 5: endpoint-scoped advisory routing helper
# ---------------------------------------------------------------------------

def resolve_routed_chat_model(
    task_type: str,
    context_length: int = 4096,
    required_capabilities: Optional[List[str]] = None,
    endpoint_id: Optional[str] = None,
    catalog_repository: Optional[Any] = None,
) -> Optional[str]:
    """Return the catalog-selected model id for *task_type*, or ``None``.

    Advisory overlay on top of the settings-derived model: callers keep their
    existing model whenever this returns ``None``.

    ``endpoint_id`` scopes selection to one endpoint. This matters because the
    factory pairs a model id with exactly one endpoint's credentials; a model
    bound to a different endpoint would be sent to the wrong host with the
    wrong key. Callers that already resolved an endpoint (e.g. via
    ``load_llm_config_from_settings()["endpoint_id"]``) should pass it.

    Fail-safe: any catalog/routing failure returns ``None`` instead of raising.
    """
    try:
        repo = catalog_repository
        if repo is None:
            from backend.data.database import get_database
            from backend.model_catalog.repository import CatalogRepository

            repo = CatalogRepository(get_database())
        result = RoutingEngine(repo).route(
            task_type=task_type,
            context_length=context_length,
            required_capabilities=required_capabilities,
            endpoint_id=endpoint_id,
        )
    except Exception as exc:  # fail-safe by design: routing is optional
        logger.debug(
            "llm_factory: routing unavailable (%s); keeping settings model", exc
        )
        return None
    model_key = result.selected_model.model_key
    return model_key.model_id if model_key is not None else None
