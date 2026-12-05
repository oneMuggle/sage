"""事实账本 → 规划上下文（2026-12-04，编排闭环 M12）。

只读：按会话 scope 读取 active / contested 事实，格式化为 planner 与
子代理 prompt 的具名区块。所有失败 fail-open（返回空串），不阻塞规划。

调用方：
- ``backend/api/legacy_routes.py``（plan_mode 系统提示、preflight 后规划注入）
- ``backend/orchestration/chat_dispatcher.py``（子代理任务包）
- ``backend/orchestration/planner.py``（消费 ``fact_context`` 具名区块）
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from backend.orchestration.fact_ledger import (
    STATUS_ACTIVE,
    STATUS_CONTESTED,
    Fact,
)

logger = logging.getLogger(__name__)

FACT_CONTEXT_MAX_CHARS = 4000
FACT_CONTEXT_MAX_FACTS = 20


def _repo():
    from backend.data.fact_ledger_repository import FactLedgerRepository

    return FactLedgerRepository()


def format_fact_context(
    facts: Sequence[Fact], max_chars: int = FACT_CONTEXT_MAX_CHARS
) -> str:
    """活跃事实 → 一行一条的 prompt 区块；冲突事实带标注。"""
    if not facts:
        return ""
    lines: List[str] = []
    for fact in facts:
        marker = "（存在冲突，谨慎采信）" if fact.status == STATUS_CONTESTED else ""
        source = f" · 来源: {fact.source}" if fact.source else ""
        lines.append(
            f"- {fact.subject}.{fact.predicate} = {fact.value}{marker}{source}"
        )
    return "\n".join(lines)[:max_chars]


def load_fact_context(
    session_id: Optional[str],
    limit: int = FACT_CONTEXT_MAX_FACTS,
    run_id: Optional[str] = None,
) -> str:
    """读取 active + contested 事实；run scope 优先，其次会话；任何异常返回空串。

    C2（2026-12-05）：运行期工具事实回写到 ``scope=run_id``，后续任务派发时
    应能读到；与 session scope 合并后按 ``(subject, predicate)`` 去重（run 优先）。
    """
    if not session_id and not run_id:
        return ""
    try:
        repo = _repo()
        facts: List[Fact] = []
        for scope in (run_id, session_id):
            if not scope:
                continue
            active, _ = repo.list_facts(
                scope=scope, status=STATUS_ACTIVE, limit=limit
            )
            contested, _ = repo.list_facts(
                scope=scope,
                status=STATUS_CONTESTED,
                limit=max(1, limit // 4),
            )
            facts.extend(active)
            facts.extend(contested)

        merged: List[Fact] = []
        seen = set()
        for fact in facts:
            key = (fact.subject, fact.predicate)
            if key in seen:
                continue
            seen.add(key)
            merged.append(fact)
            if len(merged) >= limit:
                break
        return format_fact_context(merged)
    except Exception:  # noqa: BLE001 — 账本故障不得阻塞规划
        logger.debug("fact_context 读取失败，跳过", exc_info=True)
        return ""


def attach_fact_context(
    context: Optional[Dict[str, Any]], session_id: Optional[str]
) -> Dict[str, Any]:
    """确保 planning context 为 dict 并注入事实账本区块（fail-open）。

    2026-12-05：此前注入写在 ``isinstance(preflight_context, dict)`` 分支内，
    preflight 返回 None（无 LLM / 总闸关 / 侦察异常）时 planner 拿不到既有
    账本事实。本函数把"归一化 + 注入"收敛为一步，调用方无条件使用。

    返回新 dict（不改原对象，保持不可变偏好）。
    """
    merged: Dict[str, Any] = dict(context) if isinstance(context, dict) else {}
    merged["fact_context"] = load_fact_context(session_id)
    return merged
