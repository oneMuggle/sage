"""
Semantic Memory - 语义记忆模块
使用 SQLite FTS5 全文搜索存储知识和概念
注意：暂不使用 ChromaDB，保持简单

中文支持：使用 jieba 分词，将分词结果存入独立 FTS5 表 memories_semantic_fts
（非 external-content，存分词文本而非原文，见 backend.data.database 中的
ensure_semantic_fts_schema）。写入/更新/删除由本类在 Python 侧显式同步索引
（单一事实来源，不使用触发器——历史 external-content + 触发器方案曾导致
"database disk image is malformed"）。search() 优先走 FTS5 MATCH，
命中为空或查询异常时回退 LIKE+jieba（_search_like），保证可用性。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from backend.data.database import (
    backfill_semantic_fts,
    ensure_semantic_fts_schema,
    fts_row_texts,
)
from backend.memory import scope as memory_scope
from backend.memory.auto_tag import derive_tags, normalize_tags
from backend.memory.chinese_tokenizer import tokenize, tokenize_for_search
from backend.memory.summary_text import truncate_summary
from backend.memory.time_utils import to_ms as _to_ms
from backend.memory.title_text import derive_title

logger = logging.getLogger(__name__)


class SemanticMemory:
    """
    语义记忆 - 管理知识和概念

    特性:
    - SQLite FTS5 全文搜索（基于 jieba 分词）
    - 支持摘要生成
    - 持久化存储
    - 不引入 ChromaDB（保持简单）
    """

    def __init__(self, db):
        """
        初始化语义记忆

        Args:
            db: Database 实例
        """
        self.db = db
        self._init_fts()

    def _init_fts(self) -> None:
        """确保主表与 FTS5 索引表存在且健康（schema 维护统一委托给 database 模块）。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()

        # 创建语义记忆主表
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS memories_semantic (
                id TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                title TEXT,
                summary TEXT,
                tags TEXT DEFAULT '[]',
                session_id TEXT,
                created_at INTEGER NOT NULL,
                scope TEXT DEFAULT 'user',
                project_key TEXT,
                agent_id TEXT,
                occurred_at INTEGER,
                occurred_precision TEXT,
                perspective TEXT
            )
        """)
        columns = {
            row["name"]
            for row in cursor.execute("PRAGMA table_info(memories_semantic)")
        }
        if "session_id" not in columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN session_id TEXT"
            )
            # 升级前已落库但 session_id 为 NULL 的旧语义记忆,统一回填为 'default'。
            # 必须仅在列刚被添加时执行,避免覆盖升级后新写入的合法 NULL 边界
            # (语义层非空约束由 save() 强制,这里只在迁移窗口内兜底)。
            cursor.execute(
                "UPDATE memories_semantic SET session_id = 'default' "
                "WHERE session_id IS NULL"
            )
        # P1 作用域轴（与 database.init_db 的迁移同规则，幂等）
        if "scope" not in columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN scope TEXT DEFAULT 'user'"
            )
        if "project_key" not in columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN project_key TEXT"
            )
        # P3 时间有效区（与 database.init_db 的迁移同规则，幂等）
        if "invalid_at" not in columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN invalid_at INTEGER"
            )
        if "supersedes_id" not in columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN supersedes_id TEXT"
            )
        # M3 专家维度（幂等；agent_id NULL = 共享层，非空 = 私有）
        if "agent_id" not in columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN agent_id TEXT"
            )
        # 2026-11-17 记忆详情化：结构化标题（存量行为 NULL，读取时兜底推导）。
        if "title" not in columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN title TEXT"
            )
        # M2 时间双维（与 migrations v50 同规则，幂等）
        if "occurred_at" not in columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN occurred_at INTEGER"
            )
        if "occurred_precision" not in columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN occurred_precision TEXT"
            )
        # M3 事实视角列（与 migrations v51 同规则，幂等）
        if "perspective" not in columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN perspective TEXT"
            )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_semantic_session_created "
            "ON memories_semantic(session_id, created_at DESC)"
        )
        conn.commit()

        # FTS5 独立虚拟表：结构检测/损坏自愈（database.ensure_semantic_fts_schema）
        # + 幂等回填（覆盖绕过本类直接写主表的行，如 evolution 晋升）
        if ensure_semantic_fts_schema(conn):
            backfill_semantic_fts(conn, force=True)
        else:
            backfill_semantic_fts(conn)

    def save(
        self,
        content: str,
        summary: Optional[str] = None,
        tags: Optional[List[str]] = None,
        session_id: Optional[str] = None,
        scope: Optional[str] = None,
        project_key: Optional[str] = None,
        supersedes_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        title: Optional[str] = None,
        occurred_at: Optional[int] = None,
        occurred_precision: Optional[str] = None,
        perspective: Optional[str] = None,
    ) -> str:
        """
        保存语义记忆

        Args:
            content: 记忆内容
            summary: 可选的摘要
            tags: 可选的标签列表
            session_id: 可选的关联会话 ID
            scope: 作用域 ('user'|'project'|'global')，None → 按会话
                workspace 绑定自动判定（见 backend.memory.scope）
            project_key: 项目目录（scope='project' 时生效）
            agent_id: M3 专家维度。None（默认）= 共享层，所有专家可见；
                非空 = 该专家私有（读取过滤为「私有 ∪ 共享」）
            occurred_at: M2 时间双维——事件发生时间（毫秒或秒，自动归一）
            occurred_precision: 发生日期精度 'day' | 'month' | 'year'

        Returns:
            生成的记忆 ID
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()

        memory_id = str(uuid.uuid4())
        now = int(time.time() * 1000)

        # P1 作用域轴：未显式声明时自动判定
        scope, project_key = memory_scope.finalize_scope(
            self.db, scope, project_key, session_id
        )

        # 生成摘要
        if summary is None:
            summary = self._generate_summary(content)

        # 2026-11-17 记忆详情化：标题缺省时确定性推导（不额外调 LLM）。
        if not (title or "").strip():
            title = derive_title(content)

        # 处理标签：显式标签优先；缺省时从内容自动派生（缓解标签稀疏，
        # 否则 TagCooccurrenceGraph 的共现矩阵几乎没有边）
        tag_list = normalize_tags(tags)
        if not tag_list:
            tag_list = derive_tags(content)
        tags_json = json.dumps(tag_list, ensure_ascii=False)

        # 插入主表
        occurred_ms = _to_ms(occurred_at) if occurred_at is not None else None
        if occurred_precision not in ("day", "month", "year"):
            occurred_precision = None
        if perspective not in ("world", "experience"):
            perspective = None
        cursor.execute(
            """
            INSERT INTO memories_semantic
            (id, content, title, summary, tags, session_id, created_at, scope,
             project_key, supersedes_id, agent_id,
             occurred_at, occurred_precision, perspective)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
            (memory_id, content, title, summary, tags_json, session_id, now,
             scope, project_key, supersedes_id, agent_id,
             occurred_ms, occurred_precision, perspective),
        )

        # 显式同步 FTS 索引（单一事实来源：Python 侧维护，不使用触发器，
        # 详见 backend.data.database.ensure_semantic_fts_schema 的根因说明）
        self._sync_fts_row(cursor, memory_id)

        conn.commit()
        return memory_id

    def _sync_fts_row(self, cursor: sqlite3.Cursor, memory_id: str) -> None:
        """重建指定记忆的 FTS 索引行（按 rowid 先删后插，与主表行对齐）。

        FTS 索引为辅助路径：同步失败只记 warning，不中断主表写入；
        搜索可回退 LIKE 路径，且下次 init_db 会幂等回填补齐。
        """
        try:
            row = cursor.execute(
                "SELECT rowid, content, summary, tags FROM memories_semantic WHERE id = ?",
                (memory_id,),
            ).fetchone()
            if row is None:
                return
            cursor.execute(
                "DELETE FROM memories_semantic_fts WHERE rowid = ?", (row["rowid"],)
            )
            cursor.execute(
                "INSERT INTO memories_semantic_fts (rowid, content, summary, tags) "
                "VALUES (?, ?, ?, ?)",
                (row["rowid"],) + fts_row_texts(row["content"], row["summary"], row["tags"]),
            )
        except sqlite3.DatabaseError as exc:
            logger.warning("FTS 索引同步失败 (memory_id=%s): %s", memory_id, exc)

    def _generate_summary(self, content: str, max_length: int = 150) -> str:
        """生成记忆摘要 — 实现统一委托共享工具 (D2)。"""
        return truncate_summary(content, max_length)

    def search(
        self,
        query: str,
        limit: int = 10,
        tags: Optional[List[str]] = None,
        session_id: Optional[str] = None,
        scope: Optional[str] = None,
        project_key: Optional[str] = None,
        agent_id: Optional[str] = None,
        include_private: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        搜索语义记忆

        优先走 FTS5 全文索引（jieba 分词后 MATCH）；命中为空或 FTS 查询异常时
        回退 LIKE+jieba 路径（_search_like），保证任何情况下搜索可用。
        importance/标签过滤、排序（created_at DESC）、limit 语义与原实现一致。

        Args:
            query: 搜索关键词
            limit: 返回数量限制
            tags: 可选，按标签筛选
            scope: P1 作用域过滤；给定时跨会话按作用域轴检索
            project_key: scope='project' 时必填，限定项目目录
            agent_id: M3 当前专家。给定时读取语义 = 私有 ∪ 共享；
                None 不限制（历史调用 / 管理视图）
            include_private: 策略收窄——False 时仅返回共享行

        Returns:
            匹配的记忆列表
        """
        if not query or query.strip() == "":
            return self.get_recent(
                limit,
                session_id=session_id,
                agent_id=agent_id,
                include_private=include_private,
            )

        fts_results = self._search_fts(
            query, limit, tags, session_id=session_id,
            scope=scope, project_key=project_key, agent_id=agent_id,
            include_private=include_private,
        )
        if fts_results:
            return fts_results

        # FTS 无命中（如索引尚未回填）或异常 → 回退 LIKE+jieba
        return self._search_like(
            query, limit, tags, session_id=session_id,
            scope=scope, project_key=project_key, agent_id=agent_id,
            include_private=include_private,
        )

    def _scope_conditions(
        self,
        scope: Optional[str],
        project_key: Optional[str],
        prefix: str = "",
    ) -> Optional[Tuple[str, List[Any]]]:
        """构造 P1 作用域 SQL 条件；scope 未给定时返回 None（维持会话隔离语义）。

        返回 None 表示非法组合（project 无 key），调用方应直接返回空结果。
        """
        if not scope:
            return "", []
        p = prefix
        if scope == memory_scope.SCOPE_PROJECT:
            if not project_key:
                return None
            return f"AND {p}scope = ? AND {p}project_key = ?", [scope, project_key]
        if scope == memory_scope.SCOPE_USER:
            # 存量行 scope 为 NULL 时按 user 处理
            return f"AND ({p}scope IS NULL OR {p}scope = ?)", [scope]
        return f"AND {p}scope = ?", [scope]

    def _search_fts(
        self,
        query: str,
        limit: int = 10,
        tags: Optional[List[str]] = None,
        session_id: Optional[str] = None,
        scope: Optional[str] = None,
        project_key: Optional[str] = None,
        agent_id: Optional[str] = None,
        include_private: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        走 FTS5 全文索引搜索（jieba 分词 + OR MATCH）。

        查询串由 _prepare_fts_query 生成：每个词双引号包裹（内部引号翻倍转义，
        防 FTS 语法注入）后 OR 连接。FTS 索引行通过 rowid 与主表对齐。

        Args:
            query: 原始查询
            limit: 返回数量限制
            tags: 可选，按标签筛选（主表 tags JSON 上做 LIKE 过滤，与 LIKE 路径一致）
            agent_id: M3 当前专家（私有 ∪ 共享）；None 不限制

        Returns:
            匹配的记忆列表；查询异常或无命中时返回 []，由调用方回退 LIKE 路径
        """
        match_expr = self._prepare_fts_query(query)
        if not match_expr or match_expr == '""':
            return []

        sql_parts = [
            "SELECT ms.* FROM memories_semantic ms",
            "JOIN memories_semantic_fts ON memories_semantic_fts.rowid = ms.rowid",
            # P3: 失效行(invalid_at 非空)不参与检索
            "WHERE memories_semantic_fts MATCH ? AND ms.invalid_at IS NULL",
        ]
        params: List[Any] = [match_expr]

        scope_cond = self._scope_conditions(scope, project_key, prefix="ms.")
        if scope_cond is None:
            return []
        if scope:
            # 作用域轴检索（跨会话）：不再叠加 session 过滤
            sql_parts.append(scope_cond[0])
            params.extend(scope_cond[1])
        elif session_id is not None:
            sql_parts.append("AND ms.session_id = ?")
            params.append(session_id)

        agent_sql, agent_params = memory_scope.agent_visibility_sql(
            agent_id, prefix="ms.", include_private=include_private
        )
        if agent_sql:
            sql_parts.append(agent_sql)
            params.extend(agent_params)

        # 标签过滤
        if tags:
            tag_conditions = []
            for tag in tags:
                tag_conditions.append("ms.tags LIKE ?")
                params.append(f'%"{tag}"%')
            sql_parts.append(f"AND ({' OR '.join(tag_conditions)})")

        # M1 记忆优化：BM25 相关性主排序 + created_at 确定性 tiebreak
        sql_parts.append(
            "ORDER BY bm25(memories_semantic_fts) ASC, ms.created_at DESC LIMIT ?"
        )
        params.append(limit)

        try:
            conn = self.db.get_connection()
            cursor = conn.cursor()
            cursor.execute(" ".join(sql_parts), params)
            return self._rows_to_memories(cursor.fetchall())
        except sqlite3.DatabaseError as exc:
            logger.warning("FTS5 搜索失败，回退 LIKE 路径: %s", exc)
            return []

    def _prepare_fts_query(self, query: str) -> str:
        """
        准备 FTS5 查询字符串（使用 jieba 分词）

        Args:
            query: 原始查询

        Returns:
            处理后的 FTS5 查询（jieba 分词 + 双引号包裹 + OR 连接）
        """
        return tokenize_for_search(query)

    def _search_like(
        self,
        query: str,
        limit: int = 10,
        tags: Optional[List[str]] = None,
        session_id: Optional[str] = None,
        scope: Optional[str] = None,
        project_key: Optional[str] = None,
        agent_id: Optional[str] = None,
        include_private: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        LIKE + jieba 回退搜索（FTS 索引不可用或无命中时使用）

        Args:
            query: 搜索关键词
            limit: 返回数量限制
            tags: 可选，按标签筛选
            scope: 可选，P1 作用域过滤（跨会话）
            project_key: scope='project' 时限定项目目录
            agent_id: M3 当前专家（私有 ∪ 共享）；None 不限制

        Returns:
            匹配的记忆列表
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()

        # jieba 分词，将查询拆分为多个搜索词
        tokens = [t.strip() for t in tokenize(query).split() if t.strip()]
        if not tokens:
            return self.get_recent(limit, session_id=session_id)

        scope_cond = self._scope_conditions(scope, project_key)
        if scope_cond is None:
            return []

        # 构建 LIKE OR 条件
        like_conditions = []
        params: List[Any] = []
        for token in tokens:
            like_conditions.append("(content LIKE ? OR summary LIKE ?)")
            params.extend([f"%{token}%", f"%{token}%"])

        sql_parts = [
            "SELECT * FROM memories_semantic",
            f"WHERE ({' OR '.join(like_conditions)})",
            # P3: 失效行(invalid_at 非空)不参与检索
            "AND invalid_at IS NULL",
        ]

        if scope:
            # 作用域轴检索（跨会话）：不再叠加 session 过滤
            sql_parts.append(scope_cond[0])
            params.extend(scope_cond[1])
        elif session_id is not None:
            sql_parts.append("AND session_id = ?")
            params.append(session_id)

        agent_sql, agent_params = memory_scope.agent_visibility_sql(
            agent_id, include_private=include_private
        )
        if agent_sql:
            sql_parts.append(agent_sql)
            params.extend(agent_params)

        # 标签过滤
        if tags:
            tag_conditions = []
            for tag in tags:
                tag_conditions.append("tags LIKE ?")
                params.append(f'%"{tag}"%')
            sql_parts.append(f"AND ({' OR '.join(tag_conditions)})")

        sql_parts.append("ORDER BY created_at DESC LIMIT ?")
        params.append(limit)

        cursor.execute(" ".join(sql_parts), params)
        return self._rows_to_memories(cursor.fetchall())

    @staticmethod
    def _rows_to_memories(rows: List[sqlite3.Row]) -> List[Dict[str, Any]]:
        """将数据库行转换为记忆字典列表（解析 tags JSON）。"""
        results = []
        for row in rows:
            memory = dict(row)
            if memory.get("tags"):
                try:
                    memory["tags"] = json.loads(memory["tags"])
                except json.JSONDecodeError:
                    memory["tags"] = []
            results.append(memory)
        return results

    def get_recent(
        self,
        limit: int = 20,
        session_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        include_private: bool = True,
        track_access: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        获取最近的语义记忆

        Args:
            limit: 返回数量限制
            session_id: 可选，按会话 ID 筛选
            agent_id: M3 当前专家（私有 ∪ 共享）；None 不限制
            include_private: 策略收窄——False 时仅返回共享行
            track_access: 保留参数以与 EpisodicMemory.get_recent 对齐。
                ``memories_semantic`` 表没有 access_count / accessed_at 列，
                故当前不产生效果。

        Returns:
            记忆列表
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()

        where_parts = ["invalid_at IS NULL"]
        params: List[Any] = []
        if session_id is not None:
            where_parts.append("AND session_id = ?")
            params.append(session_id)
        agent_sql, agent_params = memory_scope.agent_visibility_sql(
            agent_id, include_private=include_private
        )
        if agent_sql:
            where_parts.append(agent_sql)
            params.extend(agent_params)
        params.append(limit)

        cursor.execute(
            "SELECT * FROM memories_semantic WHERE " + " ".join(where_parts)
            + " ORDER BY created_at DESC LIMIT ?",
            params,
        )

        results = []
        for row in cursor.fetchall():
            memory = dict(row)
            if memory.get("tags"):
                try:
                    memory["tags"] = json.loads(memory["tags"])
                except json.JSONDecodeError:
                    memory["tags"] = []
            results.append(memory)

        return results

    def get_all(self, limit: int = 10000) -> List[Dict[str, Any]]:
        """
        获取所有语义记忆

        Args:
            limit: 返回数量上限（按创建时间倒序取最新的 limit 条）

        Returns:
            所有记忆列表
        """
        return self.get_recent(limit=limit)

    def exists_by_content(self, content: str) -> bool:
        """R21-B: 导入去重 —— 精确匹配 content 的语义记忆是否已存在。"""
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM memories_semantic WHERE content = ? AND invalid_at IS NULL LIMIT 1",
            (content,),
        )
        return cursor.fetchone() is not None

    def get_by_id(self, memory_id: str) -> Optional[Dict[str, Any]]:
        """
        根据 ID 获取记忆

        Args:
            memory_id: 记忆 ID

        Returns:
            记忆字典，不存在则返回 None
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()

        cursor.execute(
            """
            SELECT * FROM memories_semantic
            WHERE id = ?
        """,
            (memory_id,),
        )

        row = cursor.fetchone()
        if row:
            memory = dict(row)
            if memory.get("tags"):
                try:
                    memory["tags"] = json.loads(memory["tags"])
                except json.JSONDecodeError:
                    memory["tags"] = []
            return memory
        return None

    def delete(self, memory_id: str) -> bool:
        """
        删除语义记忆

        Args:
            memory_id: 记忆 ID

        Returns:
            是否删除成功
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()

        # 删除前取 rowid，用于同步删除 FTS 索引行
        row = cursor.execute(
            "SELECT rowid FROM memories_semantic WHERE id = ?", (memory_id,)
        ).fetchone()
        cursor.execute("DELETE FROM memories_semantic WHERE id = ?", (memory_id,))
        deleted = cursor.rowcount > 0

        if row is not None:
            try:
                cursor.execute(
                    "DELETE FROM memories_semantic_fts WHERE rowid = ?", (row["rowid"],)
                )
            except sqlite3.DatabaseError as exc:
                logger.warning("FTS 索引删除失败 (memory_id=%s): %s", memory_id, exc)

        # D1 (P6): 级联删除向量条目 (best-effort, 与 FTS 删除同模式);
        # 避免删除后向量仍被检索命中。
        try:
            cursor.execute("DELETE FROM memories_vec WHERE memory_id = ?", (memory_id,))
        except sqlite3.DatabaseError as exc:
            logger.warning("向量索引删除失败 (memory_id=%s): %s", memory_id, exc)

        conn.commit()
        if deleted:
            self._notify_invalidation_linkage(memory_id)
        return deleted

    def _notify_invalidation_linkage(self, memory_id: str) -> None:
        """M3/M4 失效联动（观察层证据重算 / 页面 retract / 实体图清链接），best-effort。"""
        try:
            from backend.memory.linkage import on_memory_invalidated

            on_memory_invalidated(self.db, memory_id)
        except Exception as exc:  # noqa: BLE001 — 联动失败不影响删除/失效主流程
            logger.debug("失效联动失败(已忽略): %s", exc)

    def invalidate(self, memory_id: str) -> bool:
        """P3 时间有效区：标记记忆"已被更新的事实取代"（invalid_at=now）。

        主表与 FTS 行保留（读路径已按 invalid_at 过滤，内容供审计与
        supersedes 链追溯）；向量条目移除，避免语义检索再命中。
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE memories_semantic
            SET invalid_at = ?
            WHERE id = ? AND invalid_at IS NULL
        """,
            (int(time.time() * 1000), memory_id),
        )
        invalidated = cursor.rowcount > 0
        if invalidated:
            try:
                cursor.execute("DELETE FROM memories_vec WHERE memory_id = ?", (memory_id,))
            except sqlite3.DatabaseError as exc:
                logger.warning("向量索引失效清理失败 (memory_id=%s): %s", memory_id, exc)
        conn.commit()
        if invalidated:
            self._notify_invalidation_linkage(memory_id)
        return invalidated

    def count(self, session_id: Optional[str] = None) -> int:
        """
        获取记忆总数（批次三 step 5：可按 session 过滤）

        Args:
            session_id: 可选，按会话 ID 严格过滤
                （spec §4.3 step 5 严禁跨 session 串味）

        Returns:
            记忆数量
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()

        if session_id is None:
            cursor.execute("SELECT COUNT(*) FROM memories_semantic WHERE invalid_at IS NULL")
        else:
            cursor.execute(
                "SELECT COUNT(*) FROM memories_semantic WHERE session_id = ? AND invalid_at IS NULL",
                (session_id,),
            )
        return cursor.fetchone()[0]

    def update_tags(self, memory_id: str, tags: List[str]) -> bool:
        """
        更新记忆标签

        FTS 索引由本方法显式同步（单一事实来源，不使用触发器，见 _sync_fts_row）。

        Args:
            memory_id: 记忆 ID
            tags: 新的标签列表

        Returns:
            是否更新成功
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()

        tags_json = json.dumps(tags, ensure_ascii=False)

        cursor.execute(
            """
            UPDATE memories_semantic
            SET tags = ?
            WHERE id = ?
        """,
            (tags_json, memory_id),
        )
        updated = cursor.rowcount > 0

        if updated:
            self._sync_fts_row(cursor, memory_id)

        conn.commit()
        return updated

    def update(
        self,
        memory_id: str,
        content: Optional[str] = None,
        title: Optional[str] = None,
        tags: Optional[List[str]] = None,
        summary: Optional[str] = None,
    ) -> bool:
        """更新一条语义记忆（2026-11-17 记忆详情化）。

        只更新显式传入的字段；``content`` 变更时 ``summary`` 默认重算、
        ``title`` 缺省/留空时按（新）内容确定性生成。主表更新后同步 FTS
        行并移除旧向量 —— 下一次检索/回填按新内容重嵌入，避免语义检索
        命中过期内容。

        Returns:
            记忆存在且已更新为 True；已失效/不存在为 False。
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()
        row = cursor.execute(
            "SELECT content, title, summary, tags FROM memories_semantic "
            "WHERE id = ? AND invalid_at IS NULL",
            (memory_id,),
        ).fetchone()
        if row is None:
            return False

        new_content = content if content is not None else row["content"]

        # 标题语义：显式给出（非空白）→ 用用户标题；未给且内容已变 →
        # 按新内容重推；未给且内容未变 → 保留既有标题，空白则兜底推导。
        if title is None:
            if content is not None:
                new_title = derive_title(new_content)
            else:
                new_title = (row["title"] or "").strip() or derive_title(new_content)
        else:
            new_title = title.strip() or derive_title(new_content)

        if summary is None:
            new_summary = (
                self._generate_summary(new_content)
                if content is not None
                else row["summary"]
            )
        else:
            new_summary = summary

        if tags is not None:
            tag_list = normalize_tags(tags) or derive_tags(new_content)
            new_tags = json.dumps(tag_list, ensure_ascii=False)
        elif content is not None:
            # 内容变更且未显式给标签 → 跟随新内容重推（与 save 缺省行为一致）。
            tag_list = derive_tags(new_content)
            new_tags = json.dumps(tag_list, ensure_ascii=False)
        else:
            new_tags = row["tags"]

        cursor.execute(
            """
            UPDATE memories_semantic
            SET content = ?, title = ?, summary = ?, tags = ?
            WHERE id = ?
            """,
            (new_content, new_title, new_summary, new_tags, memory_id),
        )
        updated = cursor.rowcount > 0

        if updated:
            self._sync_fts_row(cursor, memory_id)
            try:
                cursor.execute(
                    "DELETE FROM memories_vec WHERE memory_id = ?", (memory_id,)
                )
            except sqlite3.DatabaseError as exc:
                logger.warning("向量索引失效清理失败 (memory_id=%s): %s", memory_id, exc)

        conn.commit()
        return updated
