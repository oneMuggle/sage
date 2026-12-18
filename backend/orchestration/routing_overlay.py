"""Model-catalog auto-routing overlay（从 llm_factory 拆出，2026-12-18）。

``apply_auto_routing_overlay`` 在 ``routing.mode == "auto"`` 时把配置里的模型
替换为模型目录路由选出的模型；依赖（``load_routing_config`` /
``resolve_chat_model`` / ``resolve_routed_chat_model`` / ``_ROUTING_AUTO``）
经 ``llm_factory`` 模块属性延迟读取 —— 保持既有 monkeypatch 注入点可用。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional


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
    from backend.orchestration import llm_factory

    mode, context_length = llm_factory.load_routing_config()
    if mode != llm_factory._ROUTING_AUTO:
        return cfg
    if llm_factory.resolve_chat_model(session_id, profile_model):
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
    routed = llm_factory.resolve_routed_chat_model(**route_kwargs)
    if not routed:
        return cfg
    return {**cfg, "model": routed}


__all__ = ["apply_auto_routing_overlay"]
