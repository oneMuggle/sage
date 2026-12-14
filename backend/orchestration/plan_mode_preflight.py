"""计划模式的只读预检接入（P2-M，round5 批次 B）。

plan mode 此前只靠 ``_PLAN_MODE_DIRECTIVE`` 文本指导调研——没有预检澄清、
没有结构化事实侦察、FactReconBlock 也不可见。本模块把 multi 编排共用的
:func:`run_plan_preflight`（复杂度分类 → 需求澄清 → 只读侦察）接到计划模式：

- 澄清结论 + 事实侦察文本 → 返回给调用方追加进尾部易变区（保持头部
  system 前缀逐字节稳定，不破坏 prompt cache）；
- ``scout_facts_detail`` → ``build_client_meta_json`` → 与 multi 同一
  ``messages.client_meta`` 通道（前端 FactReconBlock 可见）。

预检本身结构性只读（scout = ``SageAgent(bare=True)`` +
``build_readonly_tool_registry``）且受既有 ``plan_preflight_enabled`` /
``SAGE_ORCH_PLAN_PREFLIGHT`` 开关门控。本模块全程 fail-open：任何异常返回
``("", None)``，调用方行为回退到纯指令模式。
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Optional, Tuple

logger = logging.getLogger(__name__)

#: 预检尾部的两个小节标题（测试与文档引用同一常量）。
CLARIFY_SECTION_TITLE = "## 需求澄清（用户确认）"
SCOUT_SECTION_TITLE = "## 事实侦察（只读预研）"
#: 澄清完成后的行为约束——预检已问过，避免主模型对同一歧义二次提问。
CLARIFY_DONE_NOTE = (
    "（以上澄清已由预检完成——没有新的关键歧义时，不要向用户重复提出同样的问题。）"
)


def _format_bullet(item: Any) -> str:
    """多行澄清结论（问句 + 选项答案）续行缩进，保持 markdown 单条目。"""
    lines = str(item).splitlines() or [""]
    head, *rest = lines
    return "\n".join([f"- {head}", *(f"  {line}" for line in rest)])


async def run_plan_mode_preflight(
    message: str,
    emit: Optional[Callable[[Any], Awaitable[None]]] = None,
    session_id: Optional[str] = None,
) -> Tuple[str, Optional[str]]:
    """运行计划模式只读预检，返回 ``(尾部文本块, client_meta_json)``。

    - 尾部文本块：``需求澄清（用户确认）`` + ``事实侦察（只读预研）`` 两小节，
      任一为空则省略；均无产物或预检关闭/失败 → 空串。
    - client_meta_json：``scout_facts_detail`` 经 ``build_client_meta_json``
      序列化（仅有事实时非空）；失败 → None。
    """
    try:
        from backend.orchestration.plan_preflight import run_plan_preflight
        from backend.orchestration.scout_facts import build_client_meta_json

        context = await run_plan_preflight(
            message, emit=emit, session_id=session_id
        )
        if not isinstance(context, dict):
            return "", None

        meta_json: Optional[str] = None
        detail = context.get("scout_facts_detail")
        if isinstance(detail, dict):
            try:
                meta_json = build_client_meta_json(detail)
            except Exception:  # noqa: BLE001 — 展示元数据失败不影响预检文本
                logger.debug("plan_mode preflight client_meta 序列化失败", exc_info=True)
                meta_json = None

        parts = []
        clarifications = context.get("clarifications")
        if isinstance(clarifications, list) and clarifications:
            bullets = "\n".join(_format_bullet(item) for item in clarifications)
            parts.append(
                f"{CLARIFY_SECTION_TITLE}\n{bullets}\n{CLARIFY_DONE_NOTE}"
            )
        scout_facts = str(context.get("scout_facts") or "").strip()
        if scout_facts:
            parts.append(f"{SCOUT_SECTION_TITLE}\n{scout_facts}")
        return "\n\n".join(parts), meta_json
    except Exception:  # noqa: BLE001 — 预检是增强，异常等同不启用
        logger.warning("plan_mode preflight 异常，跳过", exc_info=True)
        return "", None


__all__ = [
    "CLARIFY_DONE_NOTE",
    "CLARIFY_SECTION_TITLE",
    "SCOUT_SECTION_TITLE",
    "run_plan_mode_preflight",
]
