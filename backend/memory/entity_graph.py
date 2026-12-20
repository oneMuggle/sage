"""M4 实体知识图谱（持久化，替代进程内易失的 tag 共现图）。

对标 Hindsight 的 entities / unit_entities / graph traversal：
- 实体（canonical_name + 别名）持久化在 SQLite；写入记忆时把事实里的实体
  链接到记忆（增量维护，不再重启重建）；
- 图检索：query 命中实体名（子串匹配）→ 该实体链接的记忆按
  ``tanh(共享实体数 × 0.5) + 因果/语义链接权重`` 打分扩展
  （hindsight graph_retrieval 的简化版）。

别名归并只做**确定性精确匹配**（规范化 + 别名集合）—— 专名/技术名词
不做模糊合并，避免"Python 3.8 vs Python 3.11"类误并。
"""

from __future__ import annotations

import json
import logging
import math
import uuid
from typing import Any, Dict, Iterable, List, Optional

from backend.memory.time_utils import now_ms as _now_ms

logger = logging.getLogger(__name__)

_ENTITY_DDL = """
CREATE TABLE IF NOT EXISTS memory_entities (
    id TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL,
    canonical_key TEXT NOT NULL,
    entity_type TEXT,
    aliases TEXT,
    scope TEXT NOT NULL DEFAULT 'user',
    project_key TEXT,
    agent_id TEXT,
    created_at INTEGER NOT NULL
)
"""

_LINK_DDL = """
CREATE TABLE IF NOT EXISTS memory_entity_links (
    memory_id TEXT NOT NULL,
    memory_layer TEXT NOT NULL DEFAULT 'episodic',
    entity_id TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (memory_id, memory_layer, entity_id)
)
"""

_MEMORY_LINK_DDL = """
CREATE TABLE IF NOT EXISTS memory_links (
    from_id TEXT NOT NULL,
    to_id TEXT NOT NULL,
    link_type TEXT NOT NULL,
    weight REAL NOT NULL DEFAULT 1.0,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (from_id, to_id, link_type)
)
"""


#: 图检索扩展消费的 memory_links 类型（因果 + 时间；semantic 已由向量侧覆盖，
#: entity 由 memory_entity_links 表达）
CAUSAL_LINK_TYPES = ("causes", "caused_by", "temporal")

#: 链接邻居的图分数衰减：neighbor_bonus = weight × 0.5 × max(seed_score, 0.2)
_LINK_BONUS_SCALE = 0.5


def _normalize_entity_name(name: str) -> str:
    return (name or "").strip().lower()


def _parse_aliases(raw: Any) -> List[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [str(a) for a in parsed] if isinstance(parsed, list) else []


class EntityGraphStore:
    """实体图谱持久层（幂等建表，与 migrations v52 同构）。"""

    def __init__(self, db: Any):
        self.db = db
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        conn = self.db.get_connection()
        cursor = conn.cursor()
        for ddl in (_ENTITY_DDL, _LINK_DDL, _MEMORY_LINK_DDL):
            cursor.execute(ddl)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_entity_links_entity "
            "ON memory_entity_links(entity_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_entity_links_memory "
            "ON memory_entity_links(memory_id)"
        )
        conn.commit()

    # ---- 写 ----------------------------------------------------------------

    def upsert_entity(
        self,
        name: str,
        *,
        entity_type: Optional[str] = None,
        scope: str = "user",
        project_key: Optional[str] = None,
        agent_id: Optional[str] = None,
        now_ms: Optional[int] = None,
    ) -> Optional[str]:
        """按规范化名/别名精确查找实体；不存在则新建。返回实体 ID。"""
        canonical = (name or "").strip()
        key = _normalize_entity_name(canonical)
        if not key:
            return None
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT id, canonical_key, aliases FROM memory_entities "
            "WHERE scope = ? AND project_key IS ? AND agent_id IS ?",
            (scope or "user", project_key, agent_id),
        ).fetchall()
        for row in rows:
            if row["canonical_key"] == key:
                return row["id"]
            aliases = {_normalize_entity_name(a) for a in _parse_aliases(row["aliases"])}
            if key in aliases:
                return row["id"]
        entity_id = str(uuid.uuid4())
        now = now_ms if now_ms is not None else _now_ms()
        conn.execute(
            "INSERT INTO memory_entities "
            "(id, canonical_name, canonical_key, entity_type, aliases, scope, "
            "project_key, agent_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entity_id,
                canonical,
                key,
                entity_type,
                json.dumps([], ensure_ascii=False),
                scope or "user",
                project_key,
                agent_id,
                now,
            ),
        )
        conn.commit()
        return entity_id

    def link_memory(
        self,
        memory_id: str,
        memory_layer: str,
        entity_names: Iterable[str],
        *,
        scope: str = "user",
        project_key: Optional[str] = None,
        agent_id: Optional[str] = None,
        now_ms: Optional[int] = None,
    ) -> int:
        """把一批实体名链接到一条记忆（实体 upsert + 幂等链接）。返回新链接数。"""
        if not memory_id:
            return 0
        names = [str(n).strip() for n in (entity_names or []) if str(n).strip()]
        if not names:
            return 0
        now = now_ms if now_ms is not None else _now_ms()
        conn = self.db.get_connection()
        linked = 0
        seen = set()
        for name in names[:8]:  # 上限防脏输出爆炸
            entity_id = self.upsert_entity(
                name,
                scope=scope,
                project_key=project_key,
                agent_id=agent_id,
                now_ms=now,
            )
            if not entity_id or entity_id in seen:
                continue
            seen.add(entity_id)
            cursor = conn.execute(
                "INSERT OR IGNORE INTO memory_entity_links "
                "(memory_id, memory_layer, entity_id, created_at) "
                "VALUES (?, ?, ?, ?)",
                (memory_id, memory_layer or "episodic", entity_id, now),
            )
            linked += cursor.rowcount or 0
        conn.commit()
        return linked

    def remove_memory_links(self, memory_id: str) -> int:
        """删除记忆的实体链接（记忆失效/删除联动）。"""
        conn = self.db.get_connection()
        cursor = conn.execute(
            "DELETE FROM memory_entity_links WHERE memory_id = ?", (memory_id,)
        )
        conn.commit()
        return cursor.rowcount or 0

    # ---- memory_links（记忆间因果/时间边，M4 后续批次） --------------------

    def link_memories(
        self,
        from_id: str,
        to_id: str,
        link_type: str,
        weight: float = 1.0,
        *,
        now_ms: Optional[int] = None,
    ) -> bool:
        """写一条记忆间链接（幂等替换）。from/to 为空或相同返回 False。"""
        if not from_id or not to_id or str(from_id) == str(to_id):
            return False
        now = now_ms if now_ms is not None else _now_ms()
        conn = self.db.get_connection()
        conn.execute(
            "INSERT OR REPLACE INTO memory_links "
            "(from_id, to_id, link_type, weight, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (str(from_id), str(to_id), str(link_type), float(weight), now),
        )
        conn.commit()
        return True

    def links_for_memory(self, memory_id: str) -> List[Dict[str, Any]]:
        """该记忆的出/入边列表（neighbor_id/link_type/weight/direction）。"""
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT from_id, to_id, link_type, weight FROM memory_links "
            "WHERE from_id = ? OR to_id = ?",
            (str(memory_id), str(memory_id)),
        ).fetchall()
        out: List[Dict[str, Any]] = []
        for row in rows:
            fid, tid = str(row["from_id"]), str(row["to_id"])
            neighbor = tid if fid == str(memory_id) else fid
            out.append(
                {
                    "neighbor_id": neighbor,
                    "link_type": str(row["link_type"]),
                    "weight": float(row["weight"] or 0.0),
                    "direction": "out" if fid == str(memory_id) else "in",
                }
            )
        return out

    # ---- 读 ----------------------------------------------------------------

    def entities_for_memory(self, memory_id: str) -> List[str]:
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT e.canonical_name FROM memory_entity_links l "
            "JOIN memory_entities e ON e.id = l.entity_id "
            "WHERE l.memory_id = ?",
            (memory_id,),
        ).fetchall()
        return [row["canonical_name"] for row in rows]

    def query_memories(
        self,
        query: str,
        *,
        limit: int = 5,
        scope: Optional[str] = None,
        project_key: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """图检索：query 命中的实体 → 链接记忆按共享实体数打分。

        ``score = tanh(共享实体数 × 0.5)``（hindsight graph_retrieval 简化版）。
        返回按 score 降序。
        """
        text = _normalize_entity_name(query)
        if not text:
            return []
        conn = self.db.get_connection()
        sql = "SELECT id, canonical_name, canonical_key FROM memory_entities"
        params: List[Any] = []
        if scope:
            sql += " WHERE scope = ?"
            params.append(scope)
            if project_key is not None:
                sql += " AND project_key = ?"
                params.append(project_key)
        entities = conn.execute(sql, params).fetchall()
        matched_ids: List[str] = []
        for ent in entities:
            key = ent["canonical_key"]
            # 单字符实体不做子串匹配（误命中率过高）
            if len(key) > 1 and key in text:
                matched_ids.append(ent["id"])
        if not matched_ids:
            return []
        placeholders = ",".join("?" for _ in matched_ids)
        rows = conn.execute(
            f"SELECT memory_id, memory_layer, entity_id FROM memory_entity_links "
            f"WHERE entity_id IN ({placeholders})",
            matched_ids,
        ).fetchall()
        shared: Dict[str, int] = {}
        layer_of: Dict[str, str] = {}
        for row in rows:
            shared[row["memory_id"]] = shared.get(row["memory_id"], 0) + 1
            layer_of[row["memory_id"]] = row["memory_layer"]
        scored: List[Dict[str, Any]] = []
        for memory_id, count in shared.items():
            score = math.tanh(count * 0.5)
            scored.append(
                {
                    "memory_id": memory_id,
                    "memory_layer": layer_of.get(memory_id, "episodic"),
                    "score": score,
                    "shared_entities": count,
                }
            )
        scored.sort(key=lambda it: it["score"], reverse=True)
        # 因果/时间边一跳扩展：种子（实体命中）记忆的 memory_links 邻居计入
        # 图分数（weight × 0.5 × seed_score），新邻居也进入候选。
        seed_scores = {it["memory_id"]: it["score"] for it in scored[:8]}
        link_bonus: Dict[str, float] = {}
        for seed_id, seed_score in seed_scores.items():
            for link in self.links_for_memory(seed_id):
                if link["link_type"] not in CAUSAL_LINK_TYPES:
                    continue
                neighbor = link["neighbor_id"]
                if neighbor in shared:
                    continue
                link_bonus[neighbor] = link_bonus.get(neighbor, 0.0) + (
                    link["weight"] * _LINK_BONUS_SCALE * max(seed_score, 0.2)
                )
        for neighbor, bonus in link_bonus.items():
            scored.append(
                {
                    "memory_id": neighbor,
                    "memory_layer": "episodic",
                    "score": min(bonus, 1.5),
                    "shared_entities": 0,
                    "via_links": True,
                }
            )
        scored.sort(key=lambda it: it["score"], reverse=True)
        return scored[: max(1, int(limit))]

    def count(self) -> Dict[str, int]:
        conn = self.db.get_connection()
        entities = conn.execute("SELECT COUNT(*) FROM memory_entities").fetchone()[0]
        links = conn.execute("SELECT COUNT(*) FROM memory_entity_links").fetchone()[0]
        return {"entities": int(entities or 0), "links": int(links or 0)}


__all__ = ["EntityGraphStore"]
