"""M3/M4 记忆失效联动（best-effort）。

原始事实被删除 / 取代 / 失效时：
1. 观察层重算证据集合（证据清空 → 观察软失效）；
2. 因证据清空而软失效的观察 → 页面 retract（标待刷新）；
3. 实体图清掉该记忆的实体链接。
任何失败静默（绝不阻塞删除/失效主流程）。
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def on_memory_invalidated(db, memory_id: str) -> None:
    """一条持久层记忆被删除/失效后调用（episodic/semantic 的 delete/invalidate）。"""
    if db is None or not memory_id:
        return
    try:
        from backend.memory.observation import ObservationStore

        store = ObservationStore(db)
        affected = store.observations_sourced_from(memory_id)
        if affected:
            store.remove_source_memories([memory_id])
            invalidated = [
                oid
                for oid in affected
                if (store.get_by_id(oid) or {}).get("invalid_at") is not None
            ]
            if invalidated:
                try:
                    from backend.memory.pages import PagesStore

                    PagesStore(db).retract(invalidated)
                except Exception as exc:  # noqa: BLE001 — 页面联动失败不影响主流程
                    logger.debug(f"页面 retract 失败(已忽略): {exc}")
    except Exception as exc:  # noqa: BLE001 — 观察层联动失败不影响失效主流程
        logger.debug(f"观察层失效联动失败(已忽略): {exc}")
    try:
        from backend.memory.entity_graph import EntityGraphStore

        EntityGraphStore(db).remove_memory_links(memory_id)
    except Exception as exc:  # noqa: BLE001 — 实体图联动失败不影响主流程
        logger.debug(f"实体图失效联动失败(已忽略): {exc}")


__all__ = ["on_memory_invalidated"]
