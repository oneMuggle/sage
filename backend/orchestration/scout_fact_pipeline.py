"""侦察事实流水线（2026-12-04，智能体能力优化 M4）。

从 ``plan_preflight`` 拆出的三块侦察辅助：

1. **事件进度映射**：子代理事件 → 前端 plan_progress 载荷；
2. **侦察缓存服务**：按目标哈希缓存侦察事实，命中即跳过 LLM 调用；
3. **工具事实入账**：从结构化工具结果提取事实并写入事实账本。

统一失败纪律 —— fail-open：任何异常只记日志，绝不阻塞侦察主流程。
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional

from backend.orchestration.orch_settings import load_orch_settings
from backend.orchestration.plan_progress import (
    KIND_THINKING,
    KIND_TOOL_CALL,
    KIND_TOOL_RESULT,
)

logger = logging.getLogger(__name__)


def tool_name(tool_call: Any) -> str:
    """取工具名；兼容 dict 形与对象形 tool_call。"""
    if isinstance(tool_call, dict):
        name = tool_call.get("name")
        return str(name) if name else ""
    return str(getattr(tool_call, "name", "") or "")


def scout_event_to_progress(event: Any) -> Optional[dict]:
    """把侦察子代理事件映射为一条 plan_progress 载荷；无需展示返回 None。"""
    state = getattr(event, "state", None)
    state_value = getattr(state, "value", state)
    if state_value in ("thinking", "reasoning", "reasoning_delta"):
        text = (
            getattr(event, "reasoning", "") or getattr(event, "content", "") or ""
        ).strip()
        if text:
            return {"kind": KIND_THINKING, "text": text}
        return None
    if state_value == "acting":
        name = tool_name(getattr(event, "tool_call", None))
        if name:
            return {"kind": KIND_TOOL_CALL, "text": name}
        return None
    if state_value == "observing" and getattr(event, "tool_result", None):
        return {"kind": KIND_TOOL_RESULT, "text": "工具返回结果"}
    return None


def build_scout_cache_service(
    settings_loader: Optional[Callable[[], Any]] = None,
) -> Optional[Any]:
    """构造 ScoutCacheService（M4）。设置关闭或构造失败 → 返回 None（不阻塞）。

    ``settings_loader`` 由调用方传入（``plan_preflight`` 传本模块的
    ``load_orch_settings``），便于测试隔离 settings 读取。
    """
    try:
        loader = settings_loader or load_orch_settings
        settings = loader()
        if not settings.scout_cache_enabled:
            return None
        from backend.orchestration.scout_cache import ScoutCacheService

        return ScoutCacheService(ttl_hours=float(settings.scout_cache_ttl_hours))
    except Exception:  # noqa: BLE001 — 缓存构造失败回落无缓存
        logger.debug("scout_cache service 构造失败，回落无缓存", exc_info=True)
        return None


def build_fact(session_id: str, nf: Any) -> Any:
    """由 NormalizedFact 构造 FactLedger 可入账的 Fact 对象。"""
    from backend.data.fact_ledger_repository import new_fact_id
    from backend.orchestration.fact_ledger import make_fact

    return make_fact(
        scope=session_id,
        normalized=nf,
        fact_id=new_fact_id(),
        confidence=0.6,
        now_ms=int(time.time() * 1000),
    )


def ingest_tool_facts(
    session_id: Optional[str],
    facts: list,
    settings_loader: Optional[Callable[[], Any]] = None,
) -> None:
    """将 scout 工具调用中提取的 NormalizedFact 入账到事实账本。

    受 ``fact_ledger_enabled`` 开关约束（关闭则不入账）。

    fail-open：任何异常（包括 ledger 未启用）只记日志，不抛穿。
    """
    if not session_id or not facts:
        return
    try:
        loader = settings_loader or load_orch_settings
        if not loader().fact_ledger_enabled:
            return
        from backend.data.fact_ledger_repository import FactLedgerRepository

        repo = FactLedgerRepository()
        for nf in facts:
            repo.record(candidate=build_fact(session_id, nf))
    except Exception:  # noqa: BLE001 — 事实入账失败不影响侦察主流程
        logger.debug("tool_facts 入账失败，跳过", exc_info=True)


__all__ = [
    "build_fact",
    "build_scout_cache_service",
    "ingest_tool_facts",
    "scout_event_to_progress",
    "tool_name",
]
