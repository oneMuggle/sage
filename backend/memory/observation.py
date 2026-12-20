"""M3 观察层（evidence-grounded observations，对标 Hindsight observations）。

观察是「去重后的信念」：由多条原始事实整合而来，带**证据链**
（source_memory_ids / source_quotes / proof_count）与**演进史**
（observation_history，refine 保留旧文本）——把多条零散事实压成一条可维护的
信念，而不是像旧 MERGE 那样直接覆盖。

新鲜度语义：``last_evidence_at > updated_at`` 表示有新证据尚未整合（stale），
注入时标 ``[待整合]`` 并优先排进下一轮整合窗口。

本模块只做持久层（CRUD + FTS + 失效联动）；整合编排见
``backend/memory/observation_consolidation.py``。
"""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import uuid
from typing import Any, Dict, Iterable, List, Optional, Tuple

from backend.data.database import fts_row_texts
from backend.memory.auto_tag import derive_tags, normalize_tags
from backend.memory.summary_text import truncate_summary
from backend.memory.time_utils import now_ms as _now_ms
from backend.memory.title_text import derive_title

logger = logging.getLogger(__name__)

#: 每条观察的演进史保留上限（条）
HISTORY_MAX_ENTRIES = 50

_OBSERVATIONS_DDL = """
CREATE TABLE IF NOT EXISTS memories_observations (
    id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    title TEXT,
    scope TEXT NOT NULL DEFAULT 'user',
    project_key TEXT,
    agent_id TEXT,
    category TEXT,
    proof_count INTEGER NOT NULL DEFAULT 0,
    source_memory_ids TEXT NOT NULL DEFAULT '[]',
    source_quotes TEXT,
    tags TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    last_evidence_at INTEGER,
    invalid_at INTEGER,
    supersedes_id TEXT
)
"""

_HISTORY_DDL = """
CREATE TABLE IF NOT EXISTS observation_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    observation_id TEXT NOT NULL,
    content TEXT NOT NULL,
    source_memory_ids TEXT,
    replaced_at INTEGER NOT NULL
)
"""


def _parse_json_list(raw: Any) -> List[Any]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def _row_to_dict(row: Any) -> Dict[str, Any]:
    item = dict(row)
    item["source_memory_ids"] = _parse_json_list(item.get("source_memory_ids"))
    item["source_quotes"] = _parse_json_list(item.get("source_quotes"))
    item["tags"] = _parse_json_list(item.get("tags"))
    item["proof_count"] = int(item.get("proof_count") or 0)
    return item


class ObservationStore:
    """memories_observations 持久层（幂等建表，与 migrations v51 同构）。"""

    def __init__(self, db: Any):
        self.db = db
        self._ensure_schema()

    # ---- schema / FTS ------------------------------------------------------

    def _ensure_schema(self) -> None:
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(_OBSERVATIONS_DDL)
        cursor.execute(_HISTORY_DDL)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_observations_active "
            "ON memories_observations(scope, project_key)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_observation_history_obs "
            "ON observation_history(observation_id, replaced_at DESC)"
        )
        try:
            cursor.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS memories_observations_fts "
                "USING fts5(content, title, tags)"
            )
        except sqlite3.DatabaseError as exc:  # FTS5 不可用 → LIKE 兜底
            logger.warning("观察层 FTS 表创建失败: %s", exc)
        conn.commit()

    def _sync_fts_row(self, cursor: sqlite3.Cursor, obs_id: str) -> None:
        try:
            row = cursor.execute(
                "SELECT rowid, content, title, tags FROM memories_observations "
                "WHERE id = ?",
                (obs_id,),
            ).fetchone()
            if row is None:
                return
            cursor.execute(
                "DELETE FROM memories_observations_fts WHERE rowid = ?",
                (row["rowid"],),
            )
            cursor.execute(
                "INSERT INTO memories_observations_fts (rowid, content, title, tags) "
                "VALUES (?, ?, ?, ?)",
                (row["rowid"],)
                + fts_row_texts(row["content"], row["title"] or "", row["tags"] or ""),
            )
        except sqlite3.DatabaseError as exc:
            logger.warning("观察层 FTS 同步失败 (%s): %s", obs_id, exc)

    def _remove_fts_row(self, cursor: sqlite3.Cursor, obs_id: str) -> None:
        with contextlib.suppress(sqlite3.DatabaseError):
            cursor.execute(
                "DELETE FROM memories_observations_fts WHERE rowid IN "
                "(SELECT rowid FROM memories_observations WHERE id = ?)",
                (obs_id,),
            )

    # ---- 写 ----------------------------------------------------------------

    def create(
        self,
        content: str,
        *,
        title: Optional[str] = None,
        scope: str = "user",
        project_key: Optional[str] = None,
        agent_id: Optional[str] = None,
        category: Optional[str] = None,
        source_memory_ids: Optional[Iterable[str]] = None,
        source_quotes: Optional[List[Dict[str, Any]]] = None,
        tags: Optional[List[str]] = None,
        supersedes_id: Optional[str] = None,
        now_ms: Optional[int] = None,
    ) -> str:
        content = (content or "").strip()
        if not content:
            raise ValueError("observation content 不能为空")
        now = now_ms if now_ms is not None else _now_ms()
        obs_id = str(uuid.uuid4())
        source_ids = list(dict.fromkeys(str(i) for i in (source_memory_ids or [])))
        tag_list = normalize_tags(tags)
        if not tag_list:
            tag_list = derive_tags(content)
        if not (title or "").strip():
            title = derive_title(content)
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO memories_observations
            (id, content, title, scope, project_key, agent_id, category,
             proof_count, source_memory_ids, source_quotes, tags,
             created_at, updated_at, last_evidence_at, invalid_at, supersedes_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                obs_id,
                content,
                title,
                scope or "user",
                project_key if scope == "project" else None,
                agent_id,
                category,
                len(source_ids),
                json.dumps(source_ids, ensure_ascii=False),
                json.dumps(source_quotes or [], ensure_ascii=False),
                json.dumps(tag_list, ensure_ascii=False),
                now,
                now,
                now if source_ids else None,
                supersedes_id,
            ),
        )
        self._sync_fts_row(cursor, obs_id)
        conn.commit()
        return obs_id

    def attach_evidence(
        self,
        obs_id: str,
        memory_ids: Iterable[str],
        quotes: Optional[List[Dict[str, Any]]] = None,
        *,
        now_ms: Optional[int] = None,
    ) -> bool:
        """restates 路径：只挂证据（proof_count + 证据集合），不调 LLM。

        ``last_evidence_at`` 前移但 ``updated_at`` 不动 —— 证据进来了但
        信念文本还没被整合，注入时会标 stale（[待整合]）。
        """
        now = now_ms if now_ms is not None else _now_ms()
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT source_memory_ids, source_quotes, invalid_at "
            "FROM memories_observations WHERE id = ?",
            (obs_id,),
        ).fetchone()
        if row is None or row["invalid_at"] is not None:
            return False
        ids = _parse_json_list(row["source_memory_ids"])
        new_ids = [str(i) for i in memory_ids if str(i) not in ids]
        if not new_ids:
            return False
        ids.extend(new_ids)
        existing_quotes = _parse_json_list(row["source_quotes"])
        merged_quotes = existing_quotes + list(quotes or [])
        conn.execute(
            "UPDATE memories_observations SET proof_count = ?, "
            "source_memory_ids = ?, source_quotes = ?, last_evidence_at = ? "
            "WHERE id = ?",
            (
                len(ids),
                json.dumps(ids, ensure_ascii=False),
                json.dumps(merged_quotes, ensure_ascii=False),
                now,
                obs_id,
            ),
        )
        conn.commit()
        return True

    def refine(
        self,
        obs_id: str,
        new_content: str,
        *,
        source_memory_ids: Optional[Iterable[str]] = None,
        source_quotes: Optional[List[Dict[str, Any]]] = None,
        now_ms: Optional[int] = None,
    ) -> bool:
        """change 路径：重写信念文本并把旧文本写入 observation_history。

        证据集合取并集（proof_count 重算）；``updated_at`` 前移到 now
        （stale 清除）；历史超 HISTORY_MAX_ENTRIES 截断最旧。
        """
        new_content = (new_content or "").strip()
        if not new_content:
            return False
        now = now_ms if now_ms is not None else _now_ms()
        conn = self.db.get_connection()
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT content, source_memory_ids, source_quotes, invalid_at "
            "FROM memories_observations WHERE id = ?",
            (obs_id,),
        ).fetchone()
        if row is None or row["invalid_at"] is not None:
            return False
        # 演进史：旧文本 + 旧证据集合
        cursor.execute(
            "INSERT INTO observation_history (observation_id, content, "
            "source_memory_ids, replaced_at) VALUES (?, ?, ?, ?)",
            (obs_id, row["content"], row["source_memory_ids"], now),
        )
        cursor.execute(
            "DELETE FROM observation_history WHERE observation_id = ? AND id NOT IN ("
            "SELECT id FROM observation_history WHERE observation_id = ? "
            "ORDER BY replaced_at DESC, id DESC LIMIT ?)",
            (obs_id, obs_id, HISTORY_MAX_ENTRIES),
        )
        ids = _parse_json_list(row["source_memory_ids"])
        for raw_id in source_memory_ids or []:
            sid = str(raw_id)
            if sid not in ids:
                ids.append(sid)
        quotes = _parse_json_list(row["source_quotes"]) + list(source_quotes or [])
        cursor.execute(
            "UPDATE memories_observations SET content = ?, title = COALESCE(title, ?), "
            "proof_count = ?, source_memory_ids = ?, source_quotes = ?, "
            "updated_at = ?, last_evidence_at = ? WHERE id = ?",
            (
                new_content,
                derive_title(new_content),
                len(ids),
                json.dumps(ids, ensure_ascii=False),
                json.dumps(quotes, ensure_ascii=False),
                now,
                now,
                obs_id,
            ),
        )
        self._sync_fts_row(cursor, obs_id)
        conn.commit()
        return True

    def invalidate(self, obs_id: str, *, now_ms: Optional[int] = None) -> bool:
        """软失效（invalid_at 时间有效区，同持久两层表的约定）。"""
        now = now_ms if now_ms is not None else _now_ms()
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE memories_observations SET invalid_at = ? "
            "WHERE id = ? AND invalid_at IS NULL",
            (now, obs_id),
        )
        if cursor.rowcount:
            self._remove_fts_row(cursor, obs_id)
        conn.commit()
        return bool(cursor.rowcount)

    def observations_sourced_from(self, memory_id: str) -> List[str]:
        """返回所有以该记忆为证据的活跃观察 ID（失效联动用）。"""
        target = str(memory_id)
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT id, source_memory_ids FROM memories_observations "
            "WHERE invalid_at IS NULL"
        ).fetchall()
        return [
            row["id"]
            for row in rows
            if target in [str(i) for i in _parse_json_list(row["source_memory_ids"])]
        ]

    def remove_source_memories(self, memory_ids: Iterable[str]) -> int:
        """失效联动：源事实被删除/失效时重算受影响观察的证据集合。

        证据集合清空 → 观察软失效。返回受影响的观察数（best-effort）。
        """
        removed = {str(m) for m in memory_ids}
        if not removed:
            return 0
        conn = self.db.get_connection()
        # source_memory_ids 是 JSON 数组文本：粗筛所有活跃观察后在 Python 侧
        # 精确过滤（观察数量级远小于事实，全表扫可接受）。
        rows = conn.execute(
            "SELECT id, source_memory_ids FROM memories_observations "
            "WHERE invalid_at IS NULL"
        ).fetchall()
        touched = 0
        for row in rows:
            ids = [str(i) for i in _parse_json_list(row["source_memory_ids"])]
            if not (set(ids) & removed):
                continue
            remaining = [i for i in ids if i not in removed]
            touched += 1
            if remaining:
                conn.execute(
                    "UPDATE memories_observations SET source_memory_ids = ?, "
                    "proof_count = ? WHERE id = ?",
                    (
                        json.dumps(remaining, ensure_ascii=False),
                        len(remaining),
                        row["id"],
                    ),
                )
            else:
                conn.execute(
                    "UPDATE memories_observations SET invalid_at = ? WHERE id = ?",
                    (_now_ms(), row["id"]),
                )
        conn.commit()
        return touched

    # ---- 读 ----------------------------------------------------------------

    def get_by_id(self, obs_id: str) -> Optional[Dict[str, Any]]:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM memories_observations WHERE id = ?", (obs_id,)
        ).fetchone()
        return _row_to_dict(row) if row is not None else None

    def list_active(
        self,
        limit: int = 100,
        *,
        scope: Optional[str] = None,
        project_key: Optional[str] = None,
        agent_id: Optional[str] = None,
        include_private: bool = True,
    ) -> List[Dict[str, Any]]:
        conn = self.db.get_connection()
        sql = [
            "SELECT * FROM memories_observations WHERE invalid_at IS NULL",
        ]
        params: List[Any] = []
        if scope:
            sql.append("AND scope = ?")
            params.append(scope)
            if project_key is not None:
                sql.append("AND project_key = ?")
                params.append(project_key)
        if agent_id:
            if include_private:
                sql.append("AND (agent_id IS NULL OR agent_id = ?)")
                params.append(agent_id)
            else:
                sql.append("AND agent_id IS NULL")
        sql.append("ORDER BY proof_count DESC, updated_at DESC LIMIT ?")
        params.append(int(limit))
        rows = conn.execute(" ".join(sql), params).fetchall()
        return [_row_to_dict(r) for r in rows]

    def list_paged(
        self, limit: int = 20, offset: int = 0
    ) -> Tuple[List[Dict[str, Any]], int]:
        """分页列出活跃观察（updated_at 倒序）。返回 ``(items, total)``。"""
        conn = self.db.get_connection()
        total_row = conn.execute(
            "SELECT COUNT(*) FROM memories_observations WHERE invalid_at IS NULL"
        ).fetchone()
        total = int(total_row[0] or 0) if total_row else 0
        rows = conn.execute(
            "SELECT * FROM memories_observations WHERE invalid_at IS NULL "
            "ORDER BY updated_at DESC, rowid DESC LIMIT ? OFFSET ?",
            (int(limit), int(offset)),
        ).fetchall()
        return [_row_to_dict(r) for r in rows], total

    def list_history(
        self, obs_id: str, limit: int = HISTORY_MAX_ENTRIES
    ) -> List[Dict[str, Any]]:
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT * FROM observation_history WHERE observation_id = ? "
            "ORDER BY replaced_at DESC, id DESC LIMIT ?",
            (obs_id, int(limit)),
        ).fetchall()
        return [dict(r) for r in rows]

    def search(
        self,
        query: str,
        limit: int = 10,
        *,
        scope: Optional[str] = None,
        project_key: Optional[str] = None,
        agent_id: Optional[str] = None,
        include_private: bool = True,
    ) -> List[Dict[str, Any]]:
        """观察层检索：FTS5 BM25 主排序（无命中回退 LIKE）。"""
        query = (query or "").strip()
        conn = self.db.get_connection()
        if not query:
            return self.list_active(
                limit,
                scope=scope,
                project_key=project_key,
                agent_id=agent_id,
                include_private=include_private,
            )
        from backend.memory.chinese_tokenizer import tokenize_for_search

        match_expr = tokenize_for_search(query)
        if match_expr and match_expr != '""':
            sql = [
                "SELECT mo.* FROM memories_observations mo",
                "JOIN memories_observations_fts fts ON fts.rowid = mo.rowid",
                "WHERE memories_observations_fts MATCH ? AND mo.invalid_at IS NULL",
            ]
            params: List[Any] = [match_expr]
            if scope:
                sql.append("AND mo.scope = ?")
                params.append(scope)
                if project_key is not None:
                    sql.append("AND mo.project_key = ?")
                    params.append(project_key)
            if agent_id:
                if include_private:
                    sql.append("AND (mo.agent_id IS NULL OR mo.agent_id = ?)")
                    params.append(agent_id)
                else:
                    sql.append("AND mo.agent_id IS NULL")
            sql.append(
                "ORDER BY bm25(memories_observations_fts) ASC, "
                "mo.proof_count DESC, mo.updated_at DESC LIMIT ?"
            )
            params.append(int(limit))
            try:
                rows = conn.execute(" ".join(sql), params).fetchall()
                if rows:
                    return [_row_to_dict(r) for r in rows]
            except sqlite3.DatabaseError as exc:
                logger.warning("观察层 FTS 检索失败，回退 LIKE: %s", exc)
        # LIKE 兜底（jieba token 逐个匹配）
        like_sql = [
            "SELECT * FROM memories_observations WHERE invalid_at IS NULL",
        ]
        like_params: List[Any] = []
        tokens = [t for t in query.split() if t] or [query]
        like_sql.append(
            "AND (" + " OR ".join("content LIKE ?" for _ in tokens) + ")"
        )
        like_params.extend(f"%{t}%" for t in tokens)
        if scope:
            like_sql.append("AND scope = ?")
            like_params.append(scope)
            if project_key is not None:
                like_sql.append("AND project_key = ?")
                like_params.append(project_key)
        if agent_id:
            if include_private:
                like_sql.append("AND (agent_id IS NULL OR agent_id = ?)")
                like_params.append(agent_id)
            else:
                like_sql.append("AND agent_id IS NULL")
        like_sql.append("ORDER BY updated_at DESC LIMIT ?")
        like_params.append(int(limit))
        try:
            rows = conn.execute(" ".join(like_sql), like_params).fetchall()
            return [_row_to_dict(r) for r in rows]
        except sqlite3.DatabaseError:
            return []

    def count(self) -> int:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT COUNT(*) FROM memories_observations WHERE invalid_at IS NULL"
        ).fetchone()
        return int(row[0] or 0) if row else 0

    def count_stale(self) -> int:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT COUNT(*) FROM memories_observations WHERE invalid_at IS NULL "
            "AND last_evidence_at IS NOT NULL AND last_evidence_at > updated_at"
        ).fetchone()
        return int(row[0] or 0) if row else 0


def is_stale(obs: Dict[str, Any]) -> bool:
    """观察是否 stale（有新证据未整合）。"""
    last = obs.get("last_evidence_at")
    updated = obs.get("updated_at")
    if last is None or updated is None:
        return False
    try:
        return int(last) > int(updated)
    except (TypeError, ValueError):
        return False


def truncate_observation_content(content: str, max_len: int = 300) -> str:
    """观察文本裁剪（摘要式截断，复用统一工具）。"""
    return truncate_summary(content, max_len)


__all__ = [
    "HISTORY_MAX_ENTRIES",
    "ObservationStore",
    "is_stale",
    "truncate_observation_content",
]
