"""侦察结果缓存（2026-12-04，智能体能力优化 M4）。

``orch_scout_cache`` 表的薄封装：

- ``compute_cache_key(goal)`` —— 归一化 goal 后取 sha256。
- ``ScoutCacheRepository`` —— 原始 CRUD（get/put/purge）。
- ``ScoutCacheService`` —— 带 TTL 校验的 get/put，全部操作 ``try/except``
  吞异常（缓存是优化不是正确性依赖，绝不抛穿阻塞侦察流程）。

纪律：调用方（``plan_preflight._scout``）只依赖 service 层。repository 单独
暴露供测试直接操作表。
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any, Dict, Optional

from backend.data.database import get_database

logger = logging.getLogger(__name__)


def compute_cache_key(goal: str) -> str:
    """归一化 goal 后取 sha256 hex（32 字节 → 64 hex）。

    归一化：strip + 连续空白折叠为单空格 + 小写。相同语义的 goal 应命中同一条
    缓存（即使措辞微调）；不同语义不命中（TTL 兜底过期）。
    """
    normalized = " ".join(goal.strip().split()).lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class ScoutCacheRepository:
    """``orch_scout_cache`` 表的原始 CRUD。"""

    def __init__(self) -> None:
        self.db = get_database()

    def get(self, cache_key: str) -> Optional[Dict[str, Any]]:
        """读缓存行。返回 ``{"payload": dict, "expires_at": int}`` 或 None。"""
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT payload_json, expires_at FROM orch_scout_cache "
            "WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
        if row is None:
            return None
        try:
            payload = json.loads(row["payload_json"])
        except (json.JSONDecodeError, TypeError, ValueError):
            return None
        return {"payload": payload, "expires_at": row["expires_at"]}

    def put(
        self,
        cache_key: str,
        scope: str,
        goal: str,
        payload: Dict[str, Any],
        created_at: int,
        expires_at: int,
    ) -> None:
        """写入/覆盖缓存行（``INSERT OR REPLACE``）。"""
        payload_json = json.dumps(payload, ensure_ascii=False)
        conn = self.db.get_connection()
        conn.execute(
            "INSERT OR REPLACE INTO orch_scout_cache "
            "(cache_key, scope, goal, payload_json, created_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (cache_key, scope, goal, payload_json, created_at, expires_at),
        )

    def purge_expired(self, now_ms: int) -> int:
        """清除过期行，返回删除条数（维护用，不影响正确性）。"""
        conn = self.db.get_connection()
        cursor = conn.execute(
            "DELETE FROM orch_scout_cache WHERE expires_at < ?", (now_ms,)
        )
        return cursor.rowcount


class ScoutCacheService:
    """带 TTL 校验的缓存服务。所有方法吞异常（缓存是优化）。"""

    def __init__(self, ttl_hours: float = 24.0) -> None:
        self._ttl_ms = int(ttl_hours * 3600 * 1000)
        self._repo = ScoutCacheRepository()

    def get(self, goal: str) -> Optional[Dict[str, Any]]:
        """命中且未过期 → 返回 payload dict；否则 → None。"""
        try:
            key = compute_cache_key(goal)
            entry = self._repo.get(key)
            if entry is None:
                return None
            now_ms = int(time.time() * 1000)
            if now_ms >= entry["expires_at"]:
                return None
            return entry["payload"]
        except Exception:  # noqa: BLE001 — 缓存读取失败不阻塞侦察
            logger.debug("scout_cache.get 失败，回落 LLM 侦察", exc_info=True)
            return None

    def put(self, goal: str, scope: str, payload: Dict[str, Any]) -> None:
        """写入缓存。失败只记日志，不抛穿。"""
        try:
            key = compute_cache_key(goal)
            now_ms = int(time.time() * 1000)
            self._repo.put(
                cache_key=key,
                scope=scope,
                goal=goal,
                payload=payload,
                created_at=now_ms,
                expires_at=now_ms + self._ttl_ms,
            )
        except Exception:  # noqa: BLE001 — 缓存写入失败不阻塞侦察
            logger.debug("scout_cache.put 失败，跳过缓存写入", exc_info=True)


__all__ = [
    "ScoutCacheRepository",
    "ScoutCacheService",
    "compute_cache_key",
]
