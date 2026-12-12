"""记忆归档视图（P2）——软失效行的只读列表。

episodic：``is_valid = 0 AND invalid_at IS NOT NULL``（硬删行不存在）；
semantic：``invalid_at IS NOT NULL``。两表按归档时间倒序合并分页。
不提供恢复/删除入口（恢复语义留待后续批次）。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException

from backend.data.database import (  # noqa: F401 — _SQLITE_LOCK 由闭包解析
    _SQLITE_LOCK,
    make_with_db_lock,
)
from backend.memory import get_memory_manager

router = APIRouter()

logger = logging.getLogger(__name__)

_ARCHIVED_MAX_PAGE_SIZE = 100
# page 无上限时 (page-1)*page_size 可能溢出 SQLite INTEGER，直接夹紧。
_ARCHIVED_MAX_PAGE = 100_000


def with_db_lock(func):
    return make_with_db_lock(globals())(func)


@router.get("/memory/archived")
@with_db_lock
def list_archived_memories(page: int = 1, page_size: int = 20):
    """归档（软失效）记忆列表，按归档时间倒序。"""
    try:
        safe_page = max(1, min(_ARCHIVED_MAX_PAGE, int(page)))
        safe_size = max(1, min(_ARCHIVED_MAX_PAGE_SIZE, int(page_size)))
        offset = (safe_page - 1) * safe_size
        conn = get_memory_manager().episodic.db.get_connection()

        union_sql = """
            SELECT id, content, 'episodic' AS memory_type, importance,
                   created_at, invalid_at AS archived_at_ms, agent_id
            FROM memories_episodic
            WHERE is_valid = 0 AND invalid_at IS NOT NULL
            UNION ALL
            SELECT id, content, 'semantic' AS memory_type, NULL AS importance,
                   created_at, invalid_at AS archived_at_ms, NULL AS agent_id
            FROM memories_semantic
            WHERE invalid_at IS NOT NULL
        """
        total = conn.execute(
            f"SELECT COUNT(*) FROM ({union_sql})"
        ).fetchone()[0] or 0
        rows = conn.execute(
            f"{union_sql} ORDER BY archived_at_ms DESC, id ASC LIMIT ? OFFSET ?",
            [safe_size, offset],
        ).fetchall()
        items: List[Dict[str, Any]] = [
            {
                "id": row["id"],
                "content": row["content"],
                "memory_type": row["memory_type"],
                "importance": row["importance"],
                "created_at_ms": row["created_at"],
                "archived_at_ms": row["archived_at_ms"],
                "agent_id": row["agent_id"],
            }
            for row in rows
        ]
        return {
            "items": items,
            "total": int(total),
            "page": safe_page,
            "page_size": safe_size,
            "offset": offset,
        }
    except HTTPException:
        raise
    except Exception:
        logger.exception("failed to list archived memories")
        raise HTTPException(status_code=500, detail="归档列表读取失败")
