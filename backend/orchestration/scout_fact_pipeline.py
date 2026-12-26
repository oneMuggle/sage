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

        service = ScoutCacheService(
            ttl_hours=float(settings.scout_cache_ttl_hours)
        )
        # C7（2026-12-05）：构造即清理过期行（维护路径；失败全吞）。
        service.purge_expired()
        return service
    except Exception:  # noqa: BLE001 — 缓存构造失败回落无缓存
        logger.debug("scout_cache service 构造失败，回落无缓存", exc_info=True)
        return None


def build_fact(
    session_id: str,
    nf: Any,
    confidence: float = 0.6,
    source: Optional[str] = None,
) -> Any:
    """由 NormalizedFact 构造 FactLedger 可入账的 Fact 对象。

    C6（2026-12-05）：置信度分级 —— 工具结构化结果 0.8、scout 文本 0.6、
    REST 写入默认 1.0（由端点自带）。``source`` 非空且归一化结果未带来源时补上。
    """
    from backend.data.fact_ledger_repository import new_fact_id
    from backend.orchestration.fact_ledger import NormalizedFact, make_fact

    if source and not getattr(nf, "source", None):
        nf = NormalizedFact(
            subject=nf.subject,
            predicate=nf.predicate,
            value=nf.value,
            source=source,
        )
    return make_fact(
        scope=session_id,
        normalized=nf,
        fact_id=new_fact_id(),
        confidence=confidence,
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
            repo.record(candidate=build_fact(session_id, nf, confidence=0.8))
        # M9 (2026-12-26): 成功工具事实 → 作废同 scope 受阻/未能核实类事实。
        from backend.orchestration.fact_validity import retract_refuted_blocked_facts

        retract_refuted_blocked_facts(repo, session_id, reason="tool_fact_ingested")
    except Exception:  # noqa: BLE001 — 事实入账失败不影响侦察主流程
        logger.debug("tool_facts 入账失败，跳过", exc_info=True)


def _ledger_enabled(settings_loader: Optional[Callable[[], Any]]) -> bool:
    loader = settings_loader or load_orch_settings
    return bool(loader().fact_ledger_enabled)


def ingest_runtime_tool_facts(
    run_id: Optional[str],
    tool_name: str,
    content: str,
    settings_loader: Optional[Callable[[], Any]] = None,
) -> None:
    """C2（2026-12-05）：子代理工具结果 → run 级事实账本（后续任务可复用）。

    仅白名单工具 + JSON 结果；``scope=run_id`` 隔离并发 run；fail-open。
    """
    if not run_id or not content:
        return
    try:
        if not _ledger_enabled(settings_loader):
            return
        from backend.data.fact_ledger_repository import FactLedgerRepository
        from backend.orchestration.tool_fact_extractor import extract_facts_from_tool

        facts = extract_facts_from_tool(tool_name, content)
        if not facts:
            return
        repo = FactLedgerRepository()
        for nf in facts:
            repo.record(
                candidate=build_fact(
                    run_id, nf, confidence=0.8, source=tool_name or None
                )
            )
        # M9: run 内成功读取证据 → 作废 run/会话 scope 受阻类事实（f62999e2：
        # writer 读通仓库后 scout 的"不可读"事实仍是 active）。
        from backend.orchestration.fact_validity import (
            retract_refuted_blocked_facts_for_run,
        )

        retract_refuted_blocked_facts_for_run(
            repo, run_id, reason=f"runtime_tool:{tool_name}"
        )
    except Exception:  # noqa: BLE001 — 运行期事实回写绝不影响执行
        logger.debug("runtime_tool_facts 入账失败，跳过", exc_info=True)


#: C6（2026-12-05）：单次 scout 文本最多入账条数。
SCOUT_TEXT_FACT_LIMIT = 10

#: C6：scout 文本事实置信度（低于结构化工具结果的 0.8）。
SCOUT_TEXT_FACT_CONFIDENCE = 0.6


def ingest_scout_text_facts(
    session_id: Optional[str],
    text: str,
    settings_loader: Optional[Callable[[], Any]] = None,
) -> None:
    """C6（2026-12-05）：scout 最终自由文本 → 事实账本（证据分级 0.6）。

    逐行去 bullet 后用 ``normalize_fact`` 拆三元组；拆不出跳过（不落脏行）；
    最多 ``SCOUT_TEXT_FACT_LIMIT`` 条；fail-open。
    """
    if not session_id or not text:
        return
    try:
        if not _ledger_enabled(settings_loader):
            return
        from backend.data.fact_ledger_repository import FactLedgerRepository
        from backend.orchestration.fact_ledger import normalize_fact

        repo = FactLedgerRepository()
        count = 0
        for line in text.splitlines():
            if count >= SCOUT_TEXT_FACT_LIMIT:
                break
            nf = normalize_fact(line, source="scout")
            if nf is None:
                continue
            repo.record(
                candidate=build_fact(
                    session_id,
                    nf,
                    confidence=SCOUT_TEXT_FACT_CONFIDENCE,
                )
            )
            count += 1
    except Exception:  # noqa: BLE001 — 文本事实入账失败不影响侦察
        logger.debug("scout_text_facts 入账失败，跳过", exc_info=True)


__all__ = [
    "SCOUT_TEXT_FACT_CONFIDENCE",
    "SCOUT_TEXT_FACT_LIMIT",
    "build_fact",
    "build_scout_cache_service",
    "ingest_runtime_tool_facts",
    "ingest_scout_text_facts",
    "ingest_tool_facts",
    "scout_event_to_progress",
    "tool_name",
]
