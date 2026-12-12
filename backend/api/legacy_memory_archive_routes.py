"""记忆归档视图（P2/P3）——软失效行的只读列表 + 单条恢复。

episodic：``is_valid = 0 AND invalid_at IS NOT NULL``（硬删行不存在）；
semantic：``invalid_at IS NOT NULL``。两表按归档时间倒序合并分页。
P3：``POST /memory/archived/restore`` 可把误归档行恢复为 active
（episodic 置 is_valid=1 / invalid_at=NULL；semantic 置 invalid_at=NULL）。
检索与 FTS 均按归档列过滤，恢复即重新进入召回；向量缺失由
MemoryAdapter 后台 backfill 懒补齐。用户删除行（is_valid=0 且
invalid_at 为 NULL）不可恢复。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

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


class RestoreArchivedRequest(BaseModel):
    """P3: 恢复归档记忆的请求体（py38 + pydantic v1/v2 兼容）。"""

    memory_type: Literal["episodic", "semantic"]
    memory_id: str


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


@router.post("/memory/archived/restore")
@with_db_lock
def restore_archived_memory(payload: RestoreArchivedRequest):
    """P3: 恢复单条归档（软失效）记忆，恢复后重新进入召回。

    只接受当前处于归档态的行；不存在 / 已恢复 / 用户删除行 → 404。
    """
    try:
        conn = get_memory_manager().episodic.db.get_connection()
        if payload.memory_type == "episodic":
            cursor = conn.execute(
                "UPDATE memories_episodic SET is_valid = 1, invalid_at = NULL "
                "WHERE id = ? AND is_valid = 0 AND invalid_at IS NOT NULL",
                [payload.memory_id],
            )
        else:
            cursor = conn.execute(
                "UPDATE memories_semantic SET invalid_at = NULL "
                "WHERE id = ? AND invalid_at IS NOT NULL",
                [payload.memory_id],
            )
        conn.commit()
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="归档记忆不存在或已恢复")
        logger.info(
            "restored archived memory type=%s id=%s",
            payload.memory_type,
            payload.memory_id,
        )
        return {
            "restored": True,
            "memory_type": payload.memory_type,
            "memory_id": payload.memory_id,
        }
    except HTTPException:
        raise
    except Exception:
        logger.exception("failed to restore archived memory")
        raise HTTPException(status_code=500, detail="恢复归档记忆失败")
