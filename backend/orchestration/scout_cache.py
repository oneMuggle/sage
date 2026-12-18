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
from pathlib import Path
from typing import Any, Dict, Optional

from backend.data.database import get_database

logger = logging.getLogger(__name__)

#: C7（2026-12-05）：指纹覆盖的工作区文件（相对仓库根）。
_FINGERPRINT_FILES = (
    ".git/index",
    "package.json",
    "pyproject.toml",
    "backend/requirements.txt",
    "backend/requirements-py38.txt",
)


def workspace_fingerprint(workspace: Optional[Path]) -> str:
    """C7（2026-12-05）：工作区指纹 —— git HEAD + 关键文件 (size, mtime_ns)。

    缓存命中必须随工作区状态变化（同一 goal 在代码变更后应重新侦察）。
    不可用/无工作区 → 空串（缓存键退化为仅 goal，旧行为）。
    """
    if workspace is None:
        return ""
    try:
        root = Path(workspace)
        parts = []
        head = root / ".git" / "HEAD"
        if head.is_file():
            parts.append(
                "head:"
                + head.read_text(encoding="utf-8", errors="ignore").strip()
            )
        for rel in _FINGERPRINT_FILES:
            try:
                stat = (root / rel).stat()
            except OSError:
                continue
            parts.append(f"{rel}:{stat.st_size}:{stat.st_mtime_ns}")
        if not parts:
            return ""
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]
    except Exception:  # noqa: BLE001 — 指纹不可用退化为空串
        logger.debug("workspace_fingerprint 失败，退化空串", exc_info=True)
        return ""


def compute_cache_key(goal: str, fingerprint: str = "", scope: str = "") -> str:
    """归一化 goal + 工作区指纹 + 会话隐私 scope → sha256 hex（64 hex）。

    归一化：strip + 连续空白折叠为单空格 + 小写。相同语义的 goal 应命中同一条
    缓存（即使措辞微调）；指纹变化（代码/依赖变更）时不命中。

    2026-12-18：``scope`` 非空时拼入哈希材料 —— 侦察事实可能来自会话个性化
    记忆，不同会话必须互相隔离（不跨会话串用）；``scope`` 为空串时与旧键
    逐字一致（向后兼容）。
    """
    normalized = " ".join(goal.strip().split()).lower()
    material = f"{normalized}\x00{fingerprint}"
    if scope:
        material = f"{material}\x00{scope}"
    return hashlib.sha256(material.encode()).hexdigest()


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

    def get(
        self, goal: str, fingerprint: str = "", scope: str = ""
    ) -> Optional[Dict[str, Any]]:
        """命中且未过期 → 返回 payload dict；否则 → None。

        ``scope`` 需与写入时一致（会话隐私隔离；缺省空串 = 旧键语义）。
        """
        try:
            key = compute_cache_key(goal, fingerprint, scope)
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

    def put(
        self,
        goal: str,
        scope: str,
        payload: Dict[str, Any],
        fingerprint: str = "",
    ) -> None:
        """写入缓存。失败只记日志，不抛穿。scope 同时进入缓存键与记录列。"""
        try:
            key = compute_cache_key(goal, fingerprint, scope)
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

    def purge_expired(self, now_ms: Optional[int] = None) -> int:
        """C7（2026-12-05）：清理过期缓存行；返回删除条数（失败 0）。"""
        try:
            return self._repo.purge_expired(
                now_ms if now_ms is not None else int(time.time() * 1000)
            )
        except Exception:  # noqa: BLE001 — 清理失败不影响侦察
            logger.debug("scout_cache.purge_expired 失败", exc_info=True)
            return 0


__all__ = [
    "ScoutCacheRepository",
    "ScoutCacheService",
    "compute_cache_key",
    "workspace_fingerprint",
]
