"""M9/M10 侦察派发 —— scout_deep + 失败回落 web scout_lite。

从 ``plan_preflight.run_plan_preflight`` 抽出，避免主函数超过 800 行架构棘轮。
结果直接写入调用方传入的 ``result`` dict（与主函数共享同一 dict 引用）。

P1-4（2026-12-10）：抽取 ``run_deep_scout``（仅 deep 尝试，无 lite 回退），
供 academic 派发与「web+complex lite 零事实」升级共用。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Optional

from backend.orchestration.plan_progress import (
    KIND_MESSAGE,
    PLAN_STAGE_SCOUT,
    PLAN_STAGE_SCOUT_DEEP,
    STATUS_PROGRESS,
    emit_plan_progress,
    run_planning_stage,
)
from backend.orchestration.research_router import (
    research_backend_system_prompt,
    research_routing_report,
)

logger = logging.getLogger(__name__)

#: 超时异常族 —— 与 plan_preflight 保持一致。
TIMEOUT_ERRORS = (asyncio.TimeoutError, TimeoutError)

#: scout 事实原文注入 planner 的字符上限。
SCOUT_FACTS_MAX_CHARS = 4000


async def _emit(
    emit: Optional[Callable[[Dict[str, Any]], Awaitable[None]]],
    event: Dict[str, Any],
) -> None:
    if emit is None:
        return
    try:
        await emit(event)
    except Exception:  # noqa: BLE001
        logger.debug("academic_dispatch emit 失败: %s", event.get("state"), exc_info=True)


async def run_deep_scout(
    *,
    emit: Optional[Callable[[Dict[str, Any]], Awaitable[None]]],
    message: str,
    settings: Any,
    result: Dict[str, Any],
    routing_report: Dict[str, Any],
    resolve_workspace: Callable[[], Any],
) -> bool:
    """执行一次 scout_deep，成功时把结果写入 ``result`` 并返回 True。

    失败/空报告返回 False，不写 result —— 由调用方决定是否回退 lite。
    """
    from backend.orchestration import scout_deep

    await _emit(
        emit,
        {
            "state": "orch_preflight",
            "phase": "scout_deep",
            "preflight_phase": "scout_deep",
        },
    )

    report = None
    try:
        report = await run_planning_stage(
            emit,
            stage=PLAN_STAGE_SCOUT_DEEP,
            runner=lambda: asyncio.wait_for(
                scout_deep.research(
                    topic=message,
                    project_path=resolve_workspace(),
                    settings=settings,
                    progress=lambda payload: emit_plan_progress(
                        emit,
                        stage=PLAN_STAGE_SCOUT_DEEP,
                        status=STATUS_PROGRESS,
                        kind=KIND_MESSAGE,
                        text=str(payload.get("text", "")),
                    ),
                ),
                timeout=scout_deep.SCOUT_DEEP_TIMEOUT_S,
            ),
            describe_result=lambda value: (
                "调研无结果"
                if value is None
                else f"调研完成 confidence={getattr(value, 'confidence', 0)}"
            ),
        )
    except TIMEOUT_ERRORS:
        logger.warning(
            "plan_preflight: scout_deep 超时（%ss）",
            scout_deep.SCOUT_DEEP_TIMEOUT_S,
        )
    except Exception as exc:  # noqa: BLE001 — scout_deep 失败不阻塞
        logger.warning("plan_preflight: scout_deep 失败: %s", exc)

    if report is not None and report.confidence > 0 and report.findings:
        await _emit(
            emit,
            {
                "state": "research_complete",
                "research_report": report.to_dict(),
                "facts": [
                    f.to_dict() if hasattr(f, "to_dict") else str(f)
                    for f in report.findings
                ],
            },
        )
        result["research_report"] = report.to_dict()
        planner_ctx = report.to_planner_context(SCOUT_FACTS_MAX_CHARS)
        if planner_ctx:
            result["scout_facts"] = planner_ctx
        result["scout_facts_detail"] = {
            "facts": [],
            "fact_count": 0,
            "truncated": False,
            "research_report": routing_report,
        }
        logger.info(
            "plan_preflight: scout_deep 完成 confidence=%.2f findings=%d",
            report.confidence,
            len(report.findings),
        )
        return True
    if report is not None:
        logger.warning("plan_preflight: scout_deep 空报告（confidence=0）")
    return False


async def dispatch_academic_scout(
    *,
    emit: Optional[Callable[[Dict[str, Any]], Awaitable[None]]],
    message: str,
    settings: Any,
    session_id: Optional[str],
    scout_client: Any,
    client: Any,
    clarifications: list,
    result: Dict[str, Any],
    routing_report: Dict[str, Any],
    resolve_workspace: Callable[[], Any],
) -> None:
    """scout_deep 派发 + 失败回落 web scout_lite，结果写入 ``result``。

    Args:
        resolve_workspace: 惰性工作区解析回调（避免在模块顶层导入
            ``_resolve_preflight_workspace`` 造成循环依赖）。
    """
    from backend.orchestration.plan_preflight import _scout, _scout_facts_detail

    logger.info("plan_preflight: 路由=academic，调用 scout_deep")
    ok = await run_deep_scout(
        emit=emit,
        message=message,
        settings=settings,
        result=result,
        routing_report=routing_report,
        resolve_workspace=resolve_workspace,
    )
    if ok:
        return

    web_prompt = research_backend_system_prompt("web")
    facts = await run_planning_stage(
        emit,
        stage=PLAN_STAGE_SCOUT,
        runner=lambda: _scout(
            scout_client,
            message,
            emit,
            clarifications,
            max_iterations=settings.max_scout_iterations,
            fallback_client=client,
            session_id=session_id,
            system_prompt=web_prompt,
        ),
        describe_result=lambda value: "已收集事实" if value else "未收集到事实",
        detail_result=lambda facts: _scout_facts_detail(facts),
    )
    if facts:
        result["scout_facts"] = facts
        detail = _scout_facts_detail(facts)
        detail["research_report"] = research_routing_report(
            "academic",
            success=False,
            reason="scout_deep failed, fell back to web scout_lite",
        )
        result["scout_facts_detail"] = detail


async def dispatch_deep_upgrade(
    *,
    emit: Optional[Callable[[Dict[str, Any]], Awaitable[None]]],
    message: str,
    settings: Any,
    result: Dict[str, Any],
    routing_report: Dict[str, Any],
    resolve_workspace: Callable[[], Any],
) -> bool:
    """P1-4：lite 零事实时的 deep 升级（仅 deep，无 lite 回退）。

    返回是否成功写入 result；失败时调用方保留 lite 结果不动。
    """
    logger.info("plan_preflight: lite 零事实，升级 scout_deep")
    return await run_deep_scout(
        emit=emit,
        message=message,
        settings=settings,
        result=result,
        routing_report=routing_report,
        resolve_workspace=resolve_workspace,
    )


__all__ = [
    "SCOUT_FACTS_MAX_CHARS",
    "TIMEOUT_ERRORS",
    "dispatch_academic_scout",
    "dispatch_deep_upgrade",
    "run_deep_scout",
]
