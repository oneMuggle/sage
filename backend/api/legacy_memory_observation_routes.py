"""记忆观察层（M3 observations）——综合观察列表与详情端点（只读）。

- ``GET /memory/observations?page&page_size`` — 活跃观察分页（updated_at 倒序），
  带 ``proof_count`` / ``stale``（last_evidence_at > updated_at）等字段。
- ``GET /memory/observations/{obs_id}`` — 观察详情：证据来源记忆原文（按
  source_memory_ids 回查 episodic/semantic）+ 演进史（observation_history）。

数据来源：memories_observations / observation_history（迁移 v28 起）。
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

_OBS_MAX_PAGE_SIZE = 100
_OBS_MAX_PAGE = 100_000


def with_db_lock(func):
    return make_with_db_lock(globals())(func)


def _obs_store():
    """经 MemoryManager 的 db 构造观察层存储；不可用返回 None。"""
    try:
        mm = get_memory_manager()
        db = getattr(getattr(mm, "episodic", None), "db", None)
        if db is None or not hasattr(db, "get_connection"):
            return None
        from backend.memory.observation import ObservationStore

        return ObservationStore(db)
    except Exception as exc:  # noqa: BLE001 — 存储不可用按空/503 处理
        logger.debug(f"观察层存储不可用: {exc}")
        return None


def _resolve_source(mm: Any, memory_id: str) -> Dict[str, Any]:
    """把 source_memory_id 回查为记忆原文摘要（找不到时标 missing）。"""
    row = None
    layer = None
    for layer_name in ("episodic", "semantic"):
        store = getattr(mm, layer_name, None)
        if store is None:
            continue
        try:
            row = store.get_by_id(str(memory_id))
        except Exception:  # noqa: BLE001 — 单层查询失败试下一层
            row = None
        if row:
            layer = layer_name
            break
    if row is None:
        return {"id": str(memory_id), "layer": None, "missing": True}
    return {
        "id": str(memory_id),
        "layer": layer,
        "content": row.get("content"),
        "title": row.get("title"),
        "importance": row.get("importance"),
        "created_at": row.get("created_at"),
        "invalid_at": row.get("invalid_at"),
    }


@router.get("/memory/observations")
@with_db_lock
def list_observations(page: int = 1, page_size: int = 20):
    """活跃观察分页列表（新的在前）。观察层未迁移时返回空列表。"""
    safe_page = max(1, min(_OBS_MAX_PAGE, int(page)))
    safe_size = max(1, min(_OBS_MAX_PAGE_SIZE, int(page_size)))
    store = _obs_store()
    if store is None:
        return {"items": [], "total": 0, "page": safe_page, "page_size": safe_size}
    from backend.memory.observation import is_stale

    try:
        items, total = store.list_paged(
            limit=safe_size, offset=(safe_page - 1) * safe_size
        )
    except Exception as exc:  # noqa: BLE001 — 老库缺表等按空列表
        logger.debug(f"观察列表读取失败(按空处理): {exc}")
        return {"items": [], "total": 0, "page": safe_page, "page_size": safe_size}
    for item in items:
        item["stale"] = is_stale(item)
    return {"items": items, "total": total, "page": safe_page, "page_size": safe_size}


@router.get("/memory/observations/{obs_id}")
@with_db_lock
def get_observation_detail(obs_id: str):
    """单条观察详情：观察本体 + 证据来源 + 演进史。"""
    store = _obs_store()
    if store is None:
        raise HTTPException(status_code=503, detail="观察层不可用")
    from backend.memory.observation import is_stale

    obs = store.get_by_id(obs_id)
    if obs is None:
        raise HTTPException(status_code=404, detail="未找到该观察")
    obs["stale"] = is_stale(obs)
    try:
        mm = get_memory_manager()
    except Exception:  # noqa: BLE001 — manager 不可用时来源按 missing
        mm = None
    sources: List[Dict[str, Any]] = []
    for memory_id in obs.get("source_memory_ids") or []:
        if mm is None:
            sources.append({"id": str(memory_id), "layer": None, "missing": True})
        else:
            sources.append(_resolve_source(mm, str(memory_id)))
    history = [
        {
            "content": h.get("content"),
            "replaced_at": h.get("replaced_at"),
            "source_memory_ids": h.get("source_memory_ids"),
        }
        for h in store.list_history(obs_id)
    ]
    return {"observation": obs, "sources": sources, "history": history}
