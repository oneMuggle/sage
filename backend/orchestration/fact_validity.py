"""事实有效性维护（M9，2026-12-26）。

会话 f62999e2 复盘：scout 记录 6 条受阻类事实（"path_outside_workspace /
未能核实 / 工作区为空"），writer 子代理随后成功读取仓库全部文件 —— 但受阻
事实仍是 ``active``，后续任务继续以「不可读」为前提。

参考 hindsight：evidence（原始事实）与 belief 分层、``invalidate_memory_units``
归档作废、按新证据重刷派生结论。

本模块：成功读取/搜索类工具事实入账后，**作废同 scope（及 run 所属会话
scope）中受阻/未能核实类 active 事实** —— 只做确定性清理，fail-open。
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

__all__ = [
    "BLOCKED_MARKERS",
    "is_blocked_style_fact",
    "retract_refuted_blocked_facts",
    "retract_refuted_blocked_facts_for_run",
]

#: 侦察受阻/不可用类事实的文本特征 —— 出现同 scope 成功读取证据即作废。
BLOCKED_MARKERS = (
    "path_outside_workspace",
    "被拒绝",
    "被拦截",
    "未能核实",
    "未初始化",
    "工作区为空",
)


def is_blocked_style_fact(fact: Any) -> bool:
    """是否「受阻 / 未能核实」类事实。"""
    text = f"{getattr(fact, 'subject', '')}{getattr(fact, 'value', '')}"
    return any(marker in text for marker in BLOCKED_MARKERS)


def retract_refuted_blocked_facts(
    repo: Any,
    scope: str,
    reason: str,
    now_ms: Optional[int] = None,
) -> int:
    """作废 scope 内受阻类 active 事实；返回作废条数（fail-open）。"""
    if not scope:
        return 0
    try:
        facts = repo.list_facts(scope=scope, status="active")
    except Exception:  # noqa: BLE001 — 查询失败不阻塞
        return 0
    ts = now_ms if now_ms is not None else int(time.time() * 1000)
    retracted = 0
    for fact in facts or []:
        if not is_blocked_style_fact(fact):
            continue
        fact_id = getattr(fact, "fact_id", None)
        if not fact_id:
            continue
        try:
            if repo.retract(fact_id, ts):
                retracted += 1
        except Exception:  # noqa: BLE001 — 单条作废失败跳过
            logger.debug("fact_validity: retract 失败 fact_id=%s", fact_id)
    if retracted:
        logger.info(
            "fact_validity: 作废 %d 条受阻类事实（scope=%s, reason=%s）",
            retracted,
            scope,
            reason,
        )
    return retracted


def retract_refuted_blocked_facts_for_run(
    repo: Any,
    run_id: Optional[str],
    reason: str,
) -> int:
    """run 内成功读取证据 → 同时清理 run scope 与该 run 所属会话 scope。"""
    if not run_id:
        return 0
    total = retract_refuted_blocked_facts(repo, run_id, reason)
    session_id = None
    try:
        from backend.data.database import get_database

        row = get_database().get_connection().execute(
            "SELECT session_id FROM orch_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is not None:
            session_id = row[0]
    except Exception:  # noqa: BLE001 — 会话归属查询失败仅少清一个 scope
        session_id = None
    if session_id and session_id != run_id:
        total += retract_refuted_blocked_facts(repo, session_id, reason)
    return total
