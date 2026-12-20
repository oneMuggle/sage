"""记忆治理统计端点（2026-12-10 P0）。

只读聚合：各表有效条数 + 最近一次修剪/反思/固化运行 + 当前策略值。
数据全部来自既有表（memories_episodic / memories_semantic /
session_summaries / working_memory_snapshot / evolution_log），不新增迁移。
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException

from backend.data.database import (  # noqa: F401 — _SQLITE_LOCK 由闭包解析
    _SQLITE_LOCK,
    make_with_db_lock,
)
from backend.memory import get_memory_manager
from backend.memory.quality_scorer import LOW_QUALITY_THRESHOLD
from backend.scheduler.evolution import (
    _DEFAULT_MAX_MEMORIES,
    _SEMANTIC_DEFAULT_MAX_MEMORIES,
)

logger = logging.getLogger(__name__)


def with_db_lock(func):
    return make_with_db_lock(globals())(func)


router = APIRouter()

_RUN_TYPES = ("memory_pruning", "memory_reflection", "memory_consolidation")


@router.get("/memory/governance")
@with_db_lock
def get_memory_governance():
    """记忆治理面板的数据源：计数 + 最近运行 + 策略值。"""
    try:
        mm = get_memory_manager()
        conn = mm.episodic.db.get_connection()

        def _count(sql: str) -> int:
            row = conn.execute(sql).fetchone()
            return int(row[0] or 0) if row else 0

        def _safe_count(sql: str) -> int:
            try:
                return _count(sql)
            except Exception:  # noqa: BLE001 — 老库缺表（如观察层未迁移）按 0
                return 0

        counts = {
            "episodic": _count(
                "SELECT COUNT(*) FROM memories_episodic WHERE is_valid = 1"
            ),
            "semantic": _count(
                "SELECT COUNT(*) FROM memories_semantic WHERE invalid_at IS NULL"
            ),
            # M3 观察层（证据支撑的信念）与 stale 数（有新证据未整合）
            "observations": _safe_count(
                "SELECT COUNT(*) FROM memories_observations "
                "WHERE invalid_at IS NULL"
            ),
            "observations_stale": _safe_count(
                "SELECT COUNT(*) FROM memories_observations "
                "WHERE invalid_at IS NULL AND last_evidence_at IS NOT NULL "
                "AND last_evidence_at > updated_at"
            ),
            "summaries": _count("SELECT COUNT(*) FROM session_summaries"),
            "working_sessions": _count(
                "SELECT COUNT(DISTINCT session_id) FROM working_memory_snapshot"
            ),
            "working_messages": _count(
                "SELECT COUNT(*) FROM working_memory_snapshot"
            ),
        }
        last_runs = {}
        for name in _RUN_TYPES:
            try:
                row = conn.execute(
                    """
                    SELECT status, created_at, description
                    FROM evolution_log
                    WHERE evolution_type = ?
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT 1
                    """,
                    [name],
                ).fetchone()
                last_runs[name] = dict(row) if row is not None else None
            except Exception:  # noqa: BLE001 — 单任务日志读取失败不影响面板
                last_runs[name] = None
        return {
            "counts": counts,
            "last_runs": last_runs,
            "policy": {
                "quality_threshold": LOW_QUALITY_THRESHOLD,
                "max_memories": _DEFAULT_MAX_MEMORIES,
                "max_semantic_memories": _SEMANTIC_DEFAULT_MAX_MEMORIES,
            },
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
