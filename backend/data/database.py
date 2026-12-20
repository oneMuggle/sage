"""
数据库连接和初始化
SQLite 实现
"""

from __future__ import annotations

import functools
import json
import logging
import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Optional, Tuple

logger = logging.getLogger(__name__)

# Module-level SQLite 访问锁(PR B §1.2 fix / B2 下沉):被所有同步 SQLite
# 访问共享 —— @with_db_lock 装饰的 handler、SqliteStorageAdapter._sync_X,
# 以及 Database.get_connection() 返回的代理连接 (B2: 此前 Session/Message/
# memory 仓库等方法直接用共享单连接不加锁, 被工具 executor 线程 /
# asyncio.to_thread / APScheduler 线程并发调用, 存在游标交错与事务互踩风险)。
# 必须用 RLock: with _SQLITE_LOCK 块内调用仓库方法时代理会再次加锁,
# 同线程可重入; threading.Lock 在该场景下会自死锁。
# 必须用线程锁而不是 asyncio.Lock,因为 _sync_X 跑在线程池 worker
# 上,与 sync def handler 共享同一线程上下文;asyncio.Lock 只能保护
# event loop 上的协程,看不到 worker 线程。
_SQLITE_LOCK = threading.RLock()


def make_with_db_lock(target_globals):
    """构造绑定到 ``target_globals`` 命名空间的 ``with_db_lock`` 装饰器 (D3)。

    背景: FastAPI 解析 handler 的 future-import 字符串注解 (body 模型) 时,
    用 ``call.__globals__`` —— 即装饰后 wrapper 的定义模块 dict。若 wrapper
    直接定义在 database.py, 各 routes 模块 handler 的 body 模型
    (PlanUpdateRequest/ChatRequest 等) 会报 PydanticUndefinedAnnotation。

    因此这里提供单一实现: wrapper 逻辑只写一份, 用 ``types.FunctionType``
    把 wrapper 的 ``__globals__`` 重绑到调用方模块命名空间。注意 wrapper
    体内引用的 ``_SQLITE_LOCK`` 也随之改为从调用方模块解析 —— 各 routes
    模块已从本模块 import 同一对象, 语义不变。FunctionType 会丢掉
    functools.wraps 挂上的 ``__wrapped__``/``__doc__``/``__dict__`` (FastAPI
    签名解析沿 ``__wrapped__`` 链), 因此重建后必须再 wraps 一次。

    同时支持 ``async def`` handler —— 用 ``asyncio.iscoroutinefunction``
    区分: sync handler 返回 sync wrapper, async handler 返回 async wrapper
    (用 ``asyncio.Lock`` 替代 ``_SQLITE_LOCK``?—— 不, _SQLITE_LOCK 是
    threading.RLock, run_in_threadpool 内仍需要它)。
    """
    import asyncio
    import types

    lock = _SQLITE_LOCK

    def decorator(func):
        if asyncio.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args, **kwargs):
                with lock:
                    return await func(*args, **kwargs)

            rebound = types.FunctionType(
                async_wrapper.__code__,
                target_globals,
                async_wrapper.__name__,
                async_wrapper.__defaults__,
                async_wrapper.__closure__,
            )
            return functools.wraps(func)(rebound)

        @functools.wraps(func)
        def sync_wrapper(*args, **kwargs):
            with lock:
                return func(*args, **kwargs)

        # 经闭包携带锁, 重绑 __globals__ 后不依赖目标模块的任何全局名;
        # target_globals 仅服务于 FastAPI 的注解解析。
        rebound = types.FunctionType(
            sync_wrapper.__code__,
            target_globals,
            sync_wrapper.__name__,
            sync_wrapper.__defaults__,
            sync_wrapper.__closure__,
        )
        return functools.wraps(func)(rebound)

    return decorator


class _LockedCursor:
    """sqlite3.Cursor 代理: 常用方法在 _SQLITE_LOCK 内执行。

    未显式列出的属性/方法经 __getattr__ 透传 (lastrowid / description 等)。
    """

    def __init__(self, cursor: sqlite3.Cursor) -> None:
        self._cursor = cursor

    def execute(self, *args: Any, **kwargs: Any) -> _LockedCursor:
        with _SQLITE_LOCK:
            return _LockedCursor(self._cursor.execute(*args, **kwargs))

    def executemany(self, *args: Any, **kwargs: Any) -> _LockedCursor:
        with _SQLITE_LOCK:
            return _LockedCursor(self._cursor.executemany(*args, **kwargs))

    def fetchone(self) -> Any:
        with _SQLITE_LOCK:
            return self._cursor.fetchone()

    def fetchall(self) -> Any:
        with _SQLITE_LOCK:
            return self._cursor.fetchall()

    def fetchmany(self, size: Optional[int] = None) -> Any:
        with _SQLITE_LOCK:
            if size is None:
                return self._cursor.fetchmany()
            return self._cursor.fetchmany(size)

    def close(self) -> None:
        with _SQLITE_LOCK:
            self._cursor.close()

    def __iter__(self) -> _LockedCursor:
        return self

    def __next__(self) -> Any:
        with _SQLITE_LOCK:
            return next(self._cursor)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cursor, name)


class _LockedConnection:
    """sqlite3.Connection 代理: 写路径与事务边界在 _SQLITE_LOCK 内执行。

    覆盖 execute / executemany / executescript / commit / rollback / cursor。
    代理缓存于 Database 实例 (get_connection 返回同一对象, 保持身份稳定);
    真实连接仅 Database 内部持有。cursor() 返回 _LockedCursor。
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def cursor(self, *args: Any, **kwargs: Any) -> _LockedCursor:
        with _SQLITE_LOCK:
            return _LockedCursor(self._conn.cursor(*args, **kwargs))

    def execute(self, *args: Any, **kwargs: Any) -> _LockedCursor:
        with _SQLITE_LOCK:
            return _LockedCursor(self._conn.execute(*args, **kwargs))

    def executemany(self, *args: Any, **kwargs: Any) -> _LockedCursor:
        with _SQLITE_LOCK:
            return _LockedCursor(self._conn.executemany(*args, **kwargs))

    def executescript(self, *args: Any, **kwargs: Any) -> Any:
        with _SQLITE_LOCK:
            return self._conn.executescript(*args, **kwargs)

    def commit(self) -> None:
        with _SQLITE_LOCK:
            self._conn.commit()

    def rollback(self) -> None:
        with _SQLITE_LOCK:
            self._conn.rollback()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

# ==================== 语义记忆 FTS5 索引 ====================
# 独立 FTS5 表（非 external-content）+ jieba 分词文本 + Python 侧显式同步。
#
# 历史 "database disk image is malformed" 根因（WS-B 诊断结论）：
# 旧表使用 external-content 模式（content='memories_semantic'），该模式自身不存储
# 内容，要求调用方严格遵守同步协议——删除必须通过 'delete' 命令并提供索引时的原始
# 列值、UPDATE 必须先 'delete' 旧值再 insert 新值。当时的触发器/手动维护使用了
# plain DELETE 且 FTS rowid 与内容表 rowid 漂移，留下悬空索引条目，破坏 shadow
# 表 B 树，后续查询即报 malformed。修复：改用独立（存内容）FTS5 表，plain
# INSERT/UPDATE/DELETE 均合法；写入由 SemanticMemory 单一入口显式同步（无触发器）。

SEMANTIC_FTS_TABLE = "memories_semantic_fts"


def _segment_for_index(text: Optional[str]) -> str:
    """索引侧分词：jieba 搜索引擎模式（cut_for_search），空格连接。

    相比精确模式额外把长词细分出子词（如 "吃火锅" → 同时产出 "火锅"），
    保证短词查询（"火锅"）能命中包含长词的文本；查询侧用精确模式的
    tokenize_for_search 即可，因为长词本身也保留在索引中。
    """
    if not text:
        return ""
    # 延迟导入，避免 backend.data ↔ backend.memory 包级循环依赖
    import jieba

    return " ".join(w.strip() for w in jieba.cut_for_search(text) if w.strip())


def _migrate_memory_traceability(db: sqlite3.Connection) -> None:
    """Add source_turn_id / source_message_id / memory_category columns and
    supporting indexes to ``memories_episodic``.

    win7 承载：main 的 memory 子系统已改走 summary/consolidation 表，不再
    调用本迁移；但 win7 的 memory/episodic.py 仍写这三列，且存量库早于
    这些列存在。幂等，可在每次 init_db 调用。
    """
    cur = db.execute("PRAGMA table_info(memories_episodic)")
    existing_cols = {row[1] for row in cur.fetchall()}
    new_cols = {
        "source_turn_id": "TEXT",
        "source_message_id": "TEXT",
        "memory_category": "TEXT",
    }
    for col, typedef in new_cols.items():
        if col not in existing_cols:
            db.execute(f"ALTER TABLE memories_episodic ADD COLUMN {col} {typedef}")
            logger.info("migration: added memories_episodic.%s", col)
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_mem_episodic_session_turn "
        "ON memories_episodic(session_id, source_turn_id)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_mem_episodic_category "
        "ON memories_episodic(memory_category)"
    )
    db.commit()


def warm_jieba() -> None:
    """预热 jieba 词典，避免首次 FTS 写入冷启动 500ms+。

    触发场景：用户首次保存记忆时 `_segment_for_index` 调 `jieba.cut_for_search()`,
    jieba 首次执行需从磁盘加载主词典（~500ms 阻塞）。预热把这次开销从「用户请求路径」
    转移到「后台启动路径」，聊天主链路不被拖累。

    Phase 3 (startup perf)：不再在模块导入时调用——那会把 ~0.8s 计入后端导入
    关键路径。改由 backend/main.py 的 `_deferred_startup_init` 在工作线程中调用。
    jieba 的 `Tokenizer.initialize` 自带锁，与并发首次写入不会冲突。

    fail-open：jieba 缺失 / 词典损坏 → 跳过预热，不阻塞启动（首次 FTS 写入会
    触发自然加载，多花 500ms 但不影响功能）。
    """
    try:
        import jieba

        list(jieba.cut("__warmup__"))  # 触发主词典加载
        logger.debug("database: jieba pre-warmed")
    except Exception as exc:  # noqa: BLE001
        # jieba 缺失 / import 失败 / 词典损坏 — 不阻塞 backend 启动
        logger.debug("database: jieba warmup skipped (non-fatal): %s", exc)


def fts_row_texts(
    content: Optional[str], summary: Optional[str], tags_json: Optional[str]
) -> Tuple[str, str, str]:
    """生成一行 memories_semantic 写入 FTS 索引表的 jieba 分词文本三元组。

    FTS5 默认 unicode61 分词器不切分中文（整句成为一个 token），因此索引表写入
    分词后的文本而非原文，使中文 MATCH 可用。tags 为 JSON 数组字符串，展开为
    空格连接的标签文本再分词。
    """
    tags_text = ""
    if tags_json:
        try:
            tags = json.loads(tags_json)
            if isinstance(tags, list):
                tags_text = _segment_for_index(" ".join(str(t) for t in tags))
        except (json.JSONDecodeError, TypeError):
            tags_text = ""
    return (_segment_for_index(content), _segment_for_index(summary), tags_text)


def _drop_semantic_fts(cursor: sqlite3.Cursor) -> None:
    """删除 FTS 虚拟表（连带 shadow 表），并清理残留在 memories_semantic 上的旧 FTS 触发器。"""
    cursor.execute(f"DROP TABLE IF EXISTS {SEMANTIC_FTS_TABLE}")
    legacy_triggers = cursor.execute(
        "SELECT name FROM sqlite_master WHERE type = 'trigger' "
        "AND tbl_name = 'memories_semantic' AND lower(name) LIKE '%fts%'"
    ).fetchall()
    for trigger_row in legacy_triggers:
        cursor.execute(f'DROP TRIGGER IF EXISTS "{trigger_row[0]}"')


def ensure_semantic_fts_schema(conn: sqlite3.Connection) -> bool:
    """确保 memories_semantic_fts 为健康的独立 FTS5 虚拟表，返回是否发生了重建。

    处理两类坏状态（幂等，可重复调用）：
    1. 结构不可靠：非虚拟表残留，或旧 external-content 定义（malformed 根因）
       → drop 后重建为独立表；
    2. 数据损坏：轻量完整性探测（count(*)）捕获 sqlite3.DatabaseError
       （含 "malformed" / "corruption found"）→ drop 重建。

    永不抛出：FTS 为非关键路径，任何失败降级为 warning，不阻塞后端启动。
    重建后调用方应以 force=True 触发 backfill_semantic_fts 回填。
    """
    try:
        cursor = conn.cursor()
        rebuilt = False
        row = cursor.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
            (SEMANTIC_FTS_TABLE,),
        ).fetchone()
        if row is not None:
            schema_sql = (row[0] or "").replace(" ", "").lower()
            if "virtualtable" not in schema_sql or "content=" in schema_sql:
                logger.warning(
                    "memories_semantic_fts 为旧 external-content/残留结构，drop 重建为独立 FTS5 表"
                )
                _drop_semantic_fts(cursor)
                rebuilt = True
            else:
                try:
                    cursor.execute(f"SELECT count(*) FROM {SEMANTIC_FTS_TABLE}")
                    cursor.fetchone()
                except sqlite3.DatabaseError as exc:
                    logger.warning("memories_semantic_fts 损坏（%s），drop 重建", exc)
                    _drop_semantic_fts(cursor)
                    rebuilt = True
        cursor.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS {SEMANTIC_FTS_TABLE} "
            "USING fts5(content, summary, tags)"
        )
        conn.commit()
        return rebuilt
    except sqlite3.DatabaseError as exc:
        logger.warning("语义记忆 FTS 表初始化失败（搜索将降级为 LIKE）: %s", exc)
        return False


def backfill_semantic_fts(conn: sqlite3.Connection, force: bool = False) -> None:
    """幂等回填：把 memories_semantic 现有行同步进 FTS 索引表（jieba 分词）。

    - force=False：仅当两表行数不一致时回填（正常启动快速跳过，避免全量分词）；
    - force=True：整体清空重填（ensure_semantic_fts_schema 重建表后使用）。

    覆盖绕过 SemanticMemory 直接写主表的路径（如 evolution 晋升），下次 init_db
    时被同步进索引。FTS 为非关键路径，失败只记 warning，不影响主表数据与启动。
    """
    try:
        cursor = conn.cursor()
        if not force:
            fts_count = cursor.execute(f"SELECT count(*) FROM {SEMANTIC_FTS_TABLE}").fetchone()[0]
            memory_count = cursor.execute("SELECT count(*) FROM memories_semantic").fetchone()[0]
            if fts_count == memory_count:
                return
        cursor.execute(f"DELETE FROM {SEMANTIC_FTS_TABLE}")
        rows = cursor.execute(
            "SELECT rowid, content, summary, tags FROM memories_semantic"
        ).fetchall()
        for row in rows:
            cursor.execute(
                f"INSERT INTO {SEMANTIC_FTS_TABLE} (rowid, content, summary, tags) "
                "VALUES (?, ?, ?, ?)",
                (row[0],) + fts_row_texts(row[1], row[2], row[3]),
            )
        conn.commit()
    except sqlite3.DatabaseError as exc:
        logger.warning("语义记忆 FTS 回填失败（搜索将降级为 LIKE）: %s", exc)


# ==================== 待办 FTS5 索引 ====================
# 与 memories_semantic_fts 同一模式：独立（存内容）FTS5 表 + jieba 分词文本 +
# Python 侧显式同步（无触发器）。external-content 模式曾导致 malformed，
# 不在此重复。rowid = todos.id，搜索走 MATCH 后回查主表。

TODOS_FTS_TABLE = "todos_fts"


def ensure_todos_fts_schema(conn: sqlite3.Connection) -> None:
    """创建 todos_fts（幂等）。FTS5 不可用时静默降级为 LIKE 搜索。"""
    try:
        conn.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS {TODOS_FTS_TABLE} "
            "USING fts5(title, description)"
        )
        conn.commit()
    except sqlite3.DatabaseError as exc:
        logger.warning("todos FTS 表初始化失败（搜索将降级为 LIKE）: %s", exc)


def backfill_todos_fts(conn: sqlite3.Connection, force: bool = False) -> None:
    """幂等回填：把 todos 现有行同步进 todos_fts（jieba 分词）。

    - force=False：仅当两表行数不一致时回填（正常启动快速跳过）；
    - force=True：整体清空重填。

    覆盖绕过 TodoService 直接写主表的路径。FTS 为非关键路径，
    失败只记 warning，不影响主表数据与启动。
    """
    try:
        cursor = conn.cursor()
        if not force:
            fts_count = cursor.execute(
                f"SELECT count(*) FROM {TODOS_FTS_TABLE}"
            ).fetchone()[0]
            todo_count = cursor.execute("SELECT count(*) FROM todos").fetchone()[0]
            if fts_count == todo_count:
                return
        cursor.execute(f"DELETE FROM {TODOS_FTS_TABLE}")
        rows = cursor.execute(
            "SELECT id, title, description FROM todos"
        ).fetchall()
        for row in rows:
            cursor.execute(
                f"INSERT INTO {TODOS_FTS_TABLE} (rowid, title, description) "
                "VALUES (?, ?, ?)",
                (
                    row[0],
                    _segment_for_index(row[1]),
                    _segment_for_index(row[2]),
                ),
            )
        conn.commit()
    except sqlite3.DatabaseError as exc:
        logger.warning("待办 FTS 回填失败（搜索将降级为 LIKE）: %s", exc)


class Database:
    """SQLite 数据库管理"""

    def __init__(self, db_path: Optional[str] = None):
        if db_path is None:
            env_path = os.environ.get("SAGE_DB_PATH")
            if env_path:
                db_path = env_path
                # SAGE_DB_PATH 由 Electron main process 注入 (packaged 模式下
                # 指向 %APPDATA%/Sage/sage.db)。若该目录尚未被 Electron 创建
                # (首次启动 / 全新安装), sqlite3.connect() 会因父目录不存在而
                # 抛 OperationalError: unable to open database file, 进而导致
                # lifespan 失败 → 后端无法启动 → 前端白屏。防御性创建父目录。
                Path(db_path).parent.mkdir(parents=True, exist_ok=True)
            else:
                # 默认路径：项目根目录下的 data/sage.db
                base_dir = Path(__file__).parent.parent.parent
                data_dir = base_dir / "data"
                data_dir.mkdir(exist_ok=True)
                db_path = str(data_dir / "sage.db")

        self.db_path = db_path
        self._connection: Optional[sqlite3.Connection] = None
        self._conn_proxy: Optional[_LockedConnection] = None

    def get_connection(self) -> sqlite3.Connection:
        """获取数据库连接 (B2: 返回加锁代理, 全部 SQLite 访问共享 _SQLITE_LOCK)"""
        if self._connection is None:
            self._connection = sqlite3.connect(self.db_path, check_same_thread=False)
            self._connection.row_factory = sqlite3.Row
            # fix/pr-2639-ci-flake: 先设 busy_timeout 再开 WAL，避免 xdist 多 worker
            # 并发创建 data/sage.db 时 WAL pragma 立即报 "database is locked"。
            # busy_timeout=5000 让后续连接等待最多 5 秒而非立即失败。
            self._connection.execute("PRAGMA busy_timeout=5000")
            # 启用 WAL 模式提高并发性能
            self._connection.execute("PRAGMA journal_mode=WAL")
            # fix/security-perf-quickwins (2026-08-09): 启用外键约束。否则
            # session_workspace_bindings 等表的 ON DELETE CASCADE 是 silent no-op,
            # 删会话后留下悬挂行 (见 docs/technical/33-office-m1-m2-completion.md §6-2).
            self._connection.execute("PRAGMA foreign_keys=ON")
            # feat/sqlite-fast-pragma: 测试期跳过 fsync (~5x faster setup)。
            # 仅当 SAGE_TEST_FAST_SQLITE=1 时启用 synchronous=OFF。
            # 注意：synchronous=OFF 在断电/OS crash 时可能丢最后几个事务，但
            # Sage 测试用 tempfile，OS crash 后整个文件不存在 → 仅对测试场景安全。
            # 生产 DB（data/sage.db）始终保持 synchronous=FULL（默认值）。
            if os.environ.get("SAGE_TEST_FAST_SQLITE") == "1":
                self._connection.execute("PRAGMA synchronous=OFF")
            self._conn_proxy = _LockedConnection(self._connection)
        assert self._conn_proxy is not None
        return self._conn_proxy

    def close(self):
        """关闭数据库连接（在 _SQLITE_LOCK 下执行，杜绝并发 close-while-executing）。"""
        if self._connection:
            with _SQLITE_LOCK:
                self._connection.close()
            self._connection = None
            self._conn_proxy = None

    def init_db(self):
        """初始化数据库表结构"""
        conn = self.get_connection()
        cursor = conn.cursor()

        # Model catalog state is independent of legacy model settings.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS model_catalog_entries (
                provider TEXT NOT NULL, model_id TEXT NOT NULL,
                source TEXT NOT NULL, pricing_scope TEXT NOT NULL,
                data TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision > 0),
                updated_at TEXT NOT NULL,
                PRIMARY KEY(provider, model_id, source, pricing_scope)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS model_catalog_bindings (
                endpoint_id TEXT NOT NULL, model_id TEXT NOT NULL,
                provider TEXT NOT NULL, catalog_model_id TEXT NOT NULL,
                pricing_scope TEXT NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY(endpoint_id, model_id)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS model_catalog_probes (
                endpoint_id TEXT NOT NULL, model_id TEXT NOT NULL,
                data TEXT NOT NULL, effective_data TEXT NOT NULL,
                PRIMARY KEY(endpoint_id, model_id)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS model_catalog_overrides (
                endpoint_id TEXT NOT NULL, model_id TEXT NOT NULL,
                data TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision > 0),
                updated_at TEXT NOT NULL, PRIMARY KEY(endpoint_id, model_id)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS model_catalog_override_generations (
                endpoint_id TEXT NOT NULL, model_id TEXT NOT NULL,
                revision INTEGER NOT NULL CHECK(revision >= 0),
                updated_at TEXT NOT NULL, PRIMARY KEY(endpoint_id, model_id)
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS model_catalog_snapshots (
                id TEXT PRIMARY KEY, source TEXT NOT NULL,
                digest TEXT NOT NULL, created_at TEXT NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS model_catalog_snapshot_items (
                id TEXT PRIMARY KEY, snapshot_id TEXT NOT NULL,
                candidate TEXT NOT NULL, base_revision INTEGER NOT NULL,
                before_data TEXT, applied_before TEXT, applied_fields TEXT,
                clear_fields TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending', 'applied', 'ignored')),
                reviewed_at TEXT,
                FOREIGN KEY(snapshot_id) REFERENCES model_catalog_snapshots(id)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_model_catalog_snapshot_items_snapshot
            ON model_catalog_snapshot_items(snapshot_id)
        """)

        # 会话表
        # S1 (2026-09-06): run_status/last_error/last_run_at —— 会话级运行态
        # 持久化,侧边栏状态徽章数据源。idle=无运行;running/suspended=活跃流;
        # completed/failed=上一轮流终态(带时间戳与错误摘要)。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '新对话',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                last_message_at INTEGER,
                message_count INTEGER DEFAULT 0,
                metadata TEXT,
                total_tokens INTEGER DEFAULT 0,
                total_cost REAL DEFAULT 0,
                is_pinned INTEGER DEFAULT 0,
                is_archived INTEGER DEFAULT 0,
                parent_id TEXT,
                run_status TEXT DEFAULT 'idle',
                last_error TEXT,
                last_run_at INTEGER,
                specialist_id TEXT DEFAULT 'primary',
                FOREIGN KEY (parent_id) REFERENCES sessions(id)
            )
        """)

        # 消息表
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system', 'tool')),
                content TEXT NOT NULL,
                model TEXT,
                provider TEXT,
                finish_reason TEXT,
                input_tokens INTEGER,
                output_tokens INTEGER,
                total_tokens INTEGER,
                tool_calls TEXT,
                tool_call_id TEXT,
                reasoning_content TEXT,
                -- 2026-09 step-by-step: 同一 session 内 assistant 行的步序号（从 0 开始）。
                -- 单步 run → step_index=0；多步 run → 每个 ReAct 迭代产生一行 step_index=N。
                -- user/tool 行 step_index=NULL。
                step_index INTEGER,
                created_at INTEGER NOT NULL,
                latency_ms INTEGER,
                -- R38 透明度增强 (2026-09-18): 三条通知信息的持久化列。
                -- 均为 JSON-in-TEXT（同 tool_calls 先例）；解析失败时仓储层降级为 None。
                -- activated_skills: [{"name": str, "triggers_matched": [str]}]  附着于 user 行
                -- compact_info:     {"before": int, "after": int, "removed": int} 附着于续接 assistant 行
                -- memory_refs:      [{...}]                                      附着于 assistant 行
                activated_skills TEXT,
                compact_info TEXT,
                memory_refs TEXT,
                -- R81 统一参考来源 (2026-09-19): 引用溯源 JSON-in-TEXT 列。
                -- rag_citations: [{media_id, filename, mode, chunks}]  附着于 assistant 行
                -- sources:       [{kind: web|wiki|tool, ...}]          附着于终稿 assistant 行
                rag_citations TEXT,
                sources TEXT,
                -- 第二轮 C1: 终稿生成统计 JSON（输入 / 输出 tokens、首字延迟、总耗时）
                generation_stats TEXT,
                -- 2026-10-28: 用户消息展示元数据（附件 / @ 文件引用 / office 引用）。
                -- JSON-in-TEXT，只用于气泡回显，不参与 LLM 上下文。
                client_meta TEXT,
                -- 2026-11-05: 非破坏性压缩标记（epoch ms）。
                -- NULL = 正常消息（进入 LLM 上下文）；非空 = 已压缩进摘要的
                -- 展示历史（保留给会话页面完整显示，不进入 LLM 上下文）。
                compacted_at INTEGER,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            )
        """)

        # 数据库迁移：为已有数据库添加 reasoning_content 列（如果不存在）
        cursor.execute("PRAGMA table_info(messages)")
        columns = [row["name"] for row in cursor.fetchall()]
        if "reasoning_content" not in columns:
            cursor.execute("ALTER TABLE messages ADD COLUMN reasoning_content TEXT")
            conn.commit()
        # 2026-09 step-by-step: 老库加 step_index 列；已有 assistant 行 NULL → 历史视图按 0 处理。
        if "step_index" not in columns:
            cursor.execute("ALTER TABLE messages ADD COLUMN step_index INTEGER")
            conn.commit()
        # 2026-09-17 context-isolation: 老库加 segment_id/subtype 列；已有消息
        # segment_id=0（属于第 0 段）,subtype=NULL（正常消息,不是切换标记）。
        # 段索引 (session_id, segment_id, created_at) 用于按当前段过滤历史。
        if "segment_id" not in columns:
            cursor.execute("ALTER TABLE messages ADD COLUMN segment_id INTEGER DEFAULT 0")
            conn.commit()
        if "subtype" not in columns:
            cursor.execute("ALTER TABLE messages ADD COLUMN subtype TEXT")
            conn.commit()
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_segment "
            "ON messages(session_id, segment_id, created_at)"
        )
        conn.commit()
        # R38 透明度增强 (2026-09-18): 老库补三条通知列。
        # 用 try/except 包住而非仅靠 `if not in columns` 守卫：两个进程（如两个
        # worktree 共用同一 data/sage.db）可能同时读到"缺列"并都执行 ALTER，
        # 后者抛 duplicate column name 而 init_db 在 lifespan 内无兜底 → 启动失败。
        for r38_col in ("activated_skills", "compact_info", "memory_refs"):
            if r38_col not in columns:
                try:
                    cursor.execute(f"ALTER TABLE messages ADD COLUMN {r38_col} TEXT")
                    conn.commit()
                except sqlite3.OperationalError:
                    pass
        # R81 统一参考来源 (2026-09-19): 老库补两列引用载荷。
        # rag_citations: r71 附件检索溯源（原先只推事件不落库,重载即丢）;
        # sources:       web/wiki/MCP 工具命中（sources_extractor 提取）。
        # 同款双进程防御: try/except 包住 ALTER。
        for r81_col in ("rag_citations", "sources"):
            if r81_col not in columns:
                try:
                    cursor.execute(f"ALTER TABLE messages ADD COLUMN {r81_col} TEXT")
                    conn.commit()
                except sqlite3.OperationalError:
                    pass
        # 第二轮 C1 (对话阅读体验): 老库补生成统计列，同款双进程防御。
        if "generation_stats" not in columns:
            try:
                cursor.execute("ALTER TABLE messages ADD COLUMN generation_stats TEXT")
                conn.commit()
            except sqlite3.OperationalError:
                pass
        # 2026-10-28: 用户消息展示元数据（附件 / @ 文件引用 / office 引用）。
        if "client_meta" not in columns:
            try:
                cursor.execute("ALTER TABLE messages ADD COLUMN client_meta TEXT")
                conn.commit()
            except sqlite3.OperationalError:
                pass
        # 2026-11-05: 非破坏性压缩标记（老库补列；数据回填由迁移 v13 负责）。
        if "compacted_at" not in columns:
            try:
                cursor.execute("ALTER TABLE messages ADD COLUMN compacted_at INTEGER")
                conn.commit()
            except sqlite3.OperationalError:
                pass

        # DSH 对标 R1 (SE1, 2026-09-23): 会话事件日志 —— append-only 的
        # 会话事实源（对标 deepseek-harness "Model-visible ⟺ logged"）。
        # 2026-11-05 起 compaction 不再物理删行（改为 compacted_at 标记，
        # 仅移出模型上下文），事件日志仍是投影/审计/回放的唯一事实源：
        # 压缩折叠由 compaction.performed.deleted_ids 表达。
        # - (session_id, seq) UNIQUE：per-session 单调 seq，投影按 seq 升序回放；
        # - surface_op：SE2 预留 —— compaction 以 replace(start_seq, end_seq)
        #   的 surface 操作落日志，而非旁路改历史；
        # - 写入方是 session_repo 三咽喉点的同事务双写（best-effort，
        #   失败仅告警不阻断消息写入）。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS session_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                type TEXT NOT NULL,
                payload TEXT,
                surface_op TEXT,
                created_at INTEGER NOT NULL,
                UNIQUE (session_id, seq),
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_session_events_session "
            "ON session_events(session_id, seq)"
        )
        conn.commit()

        # 第二轮 C2 (对话阅读体验): 回答版本 —— 最后一轮「重新生成」时旧回答整轮
        # 归档于此（rows_json 为 messages 行原样快照），可在同一位置切换回来。
        # anchor_id = 该轮 user 消息 id；会话删除时级联删除。见 answer_version_repo。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS message_versions (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                anchor_id TEXT NOT NULL,
                rows_json TEXT NOT NULL,
                generated_at INTEGER NOT NULL,
                archived_at INTEGER NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_message_versions_anchor "
            "ON message_versions(session_id, anchor_id)"
        )
        conn.commit()

        # 会话摘要表（批次三 step 3，spec §4.3）
        # Dedicated table for compressed session summaries; deliberately
        # separate from memories_episodic so a derived summary never gets
        # mistaken for an ordinary fact. status CHECK-constrained at the SQL
        # layer to {pending, ready, failed}; error_message is required when
        # status='failed' so a broken LLM call never masquerades as a fact.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS session_summaries (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                source_turn_id TEXT,
                created_at_ms INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('pending', 'ready', 'failed')),
                content TEXT NOT NULL DEFAULT '',
                error_message TEXT,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_session_summaries_session_created
            ON session_summaries(session_id, created_at_ms DESC)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_session_summaries_status
            ON session_summaries(session_id, status)
        """)

        # 数据库迁移 (M4 会话分叉)：为已有数据库的 sessions 表添加
        # fork_root / forked_at_message_id 列（如果不存在）。两列均可空，
        # 存量行保持合法；新库走同一 ALTER 分支补齐。
        cursor.execute("PRAGMA table_info(sessions)")
        session_columns = [row["name"] for row in cursor.fetchall()]
        if "fork_root" not in session_columns:
            cursor.execute("ALTER TABLE sessions ADD COLUMN fork_root TEXT")
        if "forked_at_message_id" not in session_columns:
            cursor.execute("ALTER TABLE sessions ADD COLUMN forked_at_message_id TEXT")
        # S1 (2026-09-06) 迁移: 会话运行态三列。均可空/带默认值,存量行
        # run_status 为 NULL → 仓储层读时兜底 'idle',无需回填。
        if "run_status" not in session_columns:
            cursor.execute("ALTER TABLE sessions ADD COLUMN run_status TEXT DEFAULT 'idle'")
        if "last_error" not in session_columns:
            cursor.execute("ALTER TABLE sessions ADD COLUMN last_error TEXT")
        if "last_run_at" not in session_columns:
            cursor.execute("ALTER TABLE sessions ADD COLUMN last_run_at INTEGER")
        # 2026-10-27: 标题生成重试计数。用于区分"未尝试"与"已放弃"。
        # SQLite 不支持 ALTER COLUMN 修改 nullability，保留 title NOT NULL，
        # 用 title == '新对话' AND title_attempts == 0 作为"未生成"信号。
        if "title_attempts" not in session_columns:
            cursor.execute("ALTER TABLE sessions ADD COLUMN title_attempts INTEGER DEFAULT 0")
        # M0 (2026-11-03): 会话级专家绑定。指向 agents.id；'primary' = 主助手。
        # 存量会话回填为 'primary'（保持既有行为）。
        if "specialist_id" not in session_columns:
            cursor.execute(
                "ALTER TABLE sessions ADD COLUMN specialist_id TEXT DEFAULT 'primary'"
            )
        conn.commit()

        # 情景记忆表
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS memories_episodic (
                id TEXT PRIMARY KEY,
                session_id TEXT,
                content TEXT NOT NULL,
                title TEXT,
                summary TEXT,
                memory_type TEXT DEFAULT 'conversation',
                importance INTEGER DEFAULT 5 CHECK (importance BETWEEN 1 AND 10),
                source TEXT DEFAULT 'auto',
                tags TEXT,
                created_at INTEGER NOT NULL,
                accessed_at INTEGER,
                access_count INTEGER DEFAULT 0,
                sentiment TEXT,
                is_valid INTEGER DEFAULT 1,
                expires_at INTEGER,
                scope TEXT DEFAULT 'user',
                project_key TEXT,
                invalid_at INTEGER,
                supersedes_id TEXT,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE SET NULL
            )
        """)
        # P1 (2026-09-18) 记忆作用域轴: scope(user/project/global) + project_key
        # (session_workspace_bindings 的规范化 workspace_path)。存量行迁移后
        # 取默认值 'user'（跨项目可见），与旧行为一致。
        cursor.execute("PRAGMA table_info(memories_episodic)")
        _episodic_columns = {row["name"] for row in cursor.fetchall()}
        if "scope" not in _episodic_columns:
            cursor.execute(
                "ALTER TABLE memories_episodic ADD COLUMN scope TEXT DEFAULT 'user'"
            )
        if "project_key" not in _episodic_columns:
            cursor.execute(
                "ALTER TABLE memories_episodic ADD COLUMN project_key TEXT"
            )
        # P3 (2026-09-20) 时间有效区 (Zep/Graphiti 简化版): invalid_at 非空 =
        # 该记忆已被更新的事实取代（"失效"），与 is_valid=0（用户删除）区分。
        if "invalid_at" not in _episodic_columns:
            cursor.execute(
                "ALTER TABLE memories_episodic ADD COLUMN invalid_at INTEGER"
            )
        if "supersedes_id" not in _episodic_columns:
            cursor.execute(
                "ALTER TABLE memories_episodic ADD COLUMN supersedes_id TEXT"
            )
        # M3 (2026-11-04): 记忆专家维度。NULL = 共享层（存量行保持原样），
        # 非空 = 该专家私有；读取过滤为「私有 ∪ 共享」。
        if "agent_id" not in _episodic_columns:
            cursor.execute(
                "ALTER TABLE memories_episodic ADD COLUMN agent_id TEXT"
            )
        # 2026-11-17 记忆详情化：结构化标题（写入时确定性生成/LLM 提取/用户手填）。
        # 存量行为 NULL —— 读取路径（_enrich_memory_records）按 content 兜底推导。
        if "title" not in _episodic_columns:
            cursor.execute(
                "ALTER TABLE memories_episodic ADD COLUMN title TEXT"
            )
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_episodic_scope_project
            ON memories_episodic(scope, project_key)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_episodic_agent
            ON memories_episodic(agent_id, scope, project_key)
        """)

        # win7-only（Task 4 / Gap A）：补 source_turn_id 等三列，见 _migrate_memory_traceability。
        _migrate_memory_traceability(conn)

        # 记忆级反馈表（Phase 4）：每条记忆只保留最新一条反馈，id 由
        # ``"{memory_type}:{memory_id}"`` 组成，写入走 INSERT OR REPLACE。
        # memory_type 取值 episodic / semantic；feedback 取值 up / down /
        # neutral；created_at 为毫秒级时间戳。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS memories_feedback (
                id TEXT PRIMARY KEY,
                memory_id TEXT NOT NULL,
                memory_type TEXT NOT NULL,
                feedback TEXT NOT NULL,
                reason TEXT,
                created_at INTEGER NOT NULL
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_mem_feedback_memory
            ON memories_feedback(memory_id, memory_type)
        """)

        # 技能定义不再由 SQLite ``skills`` 表承载。
        # 当前实现从 SkillRegistry / SKILL.md 文件加载；故新数据库不得创建
        # 孤儿 ``skills`` 表。已有数据库中的旧表不主动 DROP，以保留用户数据。

        # 技能使用统计表（借鉴 hermes-agent 的 .usage.json 概念）:
        # 按技能名聚合 use_count / success_count / fail_count / last_used_at,
        # 供技能生命周期（curator）与前端使用统计使用。
        # registry（InprocSkillAdapter）是技能来源真相, 本表只记聚合统计。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS skill_usage (
                name TEXT PRIMARY KEY,
                use_count INTEGER DEFAULT 0,
                success_count INTEGER DEFAULT 0,
                fail_count INTEGER DEFAULT 0,
                last_used_at INTEGER
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_skill_usage_last_used
            ON skill_usage(last_used_at DESC)
        """)

        # 数据库迁移：为已有数据库的 skill_usage 表添加 fail_count 列
        # （Task 1: background-review 2026-08-02）。
        cursor.execute("PRAGMA table_info(skill_usage)")
        skill_usage_columns = [row["name"] for row in cursor.fetchall()]
        if "fail_count" not in skill_usage_columns:
            cursor.execute(
                "ALTER TABLE skill_usage ADD COLUMN fail_count INTEGER DEFAULT 0"
            )

        # 技能生命周期（curator）表：归档软标记（spec 2026-08-02-skill-curator-lifecycle）。
        # 独立于 skill_usage —— 从未使用的技能无 usage 行但同样可归档，需以 name
        # 独立寻址。archived_at 记归档时刻（ms epoch），未归档为 NULL。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS skill_lifecycle (
                name TEXT PRIMARY KEY,
                archived INTEGER DEFAULT 0,
                archived_at INTEGER,
                enabled INTEGER DEFAULT 1,
                enabled_at INTEGER
            )
        """)

        # 数据库迁移：为已有数据库的 skill_lifecycle 表补齐技能开关列。
        # enabled 默认 1，确保历史技能和未登记技能保持启用语义；enabled_at
        # 仅记录显式切换时间，存量行保持 NULL。
        cursor.execute("PRAGMA table_info(skill_lifecycle)")
        skill_lifecycle_columns = [row["name"] for row in cursor.fetchall()]
        if "enabled" not in skill_lifecycle_columns:
            cursor.execute(
                "ALTER TABLE skill_lifecycle ADD COLUMN enabled INTEGER DEFAULT 1"
            )
        if "enabled_at" not in skill_lifecycle_columns:
            cursor.execute(
                "ALTER TABLE skill_lifecycle ADD COLUMN enabled_at INTEGER"
            )
        conn.commit()

        # 用户偏好表
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS preferences (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                value_type TEXT DEFAULT 'string',
                description TEXT,
                category TEXT DEFAULT 'general',
                created_at INTEGER NOT NULL,
                updated_at INTEGER
            )
        """)

        # 用户画像表 (USER.md 概念, 借鉴 hermes-agent):
        # 持久化"关于用户的知识"（偏好 / 沟通风格 / 工作习惯 / 身份）,
        # 与通用记忆分离, 以冻结快照方式始终注入 system prompt。
        # category 取值: preference / communication_style / workflow_habit / identity
        #   / goal / environment
        #
        # v2 治理列 (2026-11-18 fix/user-profile-memory-governance):
        #   supersedes_id       — 旧行 id, 本条覆盖了它（冲突消解链）
        #   invalidated_at      — 0 或 NULL 表示生效; >0 表示被覆盖的时间戳 ms
        #   source              — 写入来源: per_turn / evolution / manual
        #   evidence_session_id — 来源会话 id, 用于来源溯源
        #   last_confirmed_at   — 最近一次被确认（重复命中）的时间戳 ms
        #   dimension           — 结构化维度键（如 response_length），NULL 表示自由文本
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS user_profile (
                id TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'preference',
                importance INTEGER DEFAULT 5 CHECK (importance BETWEEN 1 AND 10),
                created_at INTEGER NOT NULL,
                updated_at INTEGER,
                supersedes_id TEXT,
                invalidated_at INTEGER,
                source TEXT DEFAULT 'manual',
                evidence_session_id TEXT,
                last_confirmed_at INTEGER,
                dimension TEXT
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_user_profile_category
            ON user_profile(category)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_user_profile_importance
            ON user_profile(importance DESC)
        """)
        # v2 治理列迁移 (2026-11-18 fix/user-profile-memory-governance):
        # 老库 user_profile 表可能缺 supersedes_id / invalidated_at / source /
        # evidence_session_id / last_confirmed_at / dimension 这些列；新库走
        # CREATE TABLE 直接带上，老库用 ALTER ADD COLUMN 增量补。双进程防御：
        # try/except 吞 "duplicate column name"。
        # 必须在建 idx_user_profile_active 之前执行——部分索引引用 invalidated_at，
        # 老库缺列时先建索引会直接抛 "no such column" 导致 init_db 失败。
        cursor.execute("PRAGMA table_info(user_profile)")
        _profile_columns = {row["name"] for row in cursor.fetchall()}
        _profile_v2_cols = [
            ("supersedes_id", "TEXT"),
            ("invalidated_at", "INTEGER"),
            ("source", "TEXT DEFAULT 'manual'"),
            ("evidence_session_id", "TEXT"),
            ("last_confirmed_at", "INTEGER"),
            ("dimension", "TEXT"),
        ]
        for _col_name, _col_def in _profile_v2_cols:
            if _col_name not in _profile_columns:
                try:
                    cursor.execute(
                        f"ALTER TABLE user_profile ADD COLUMN {_col_name} {_col_def}"
                    )
                    conn.commit()
                except sqlite3.OperationalError:
                    pass
        # 仅含"生效中"条目的部分索引 —— get_core_items / list 走它避免全表扫
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_user_profile_active
            ON user_profile(category, dimension)
            WHERE invalidated_at = 0 OR invalidated_at IS NULL
        """)

        # 项目画像表 (P2 scope 轴: 项目级 "MEMORY.md")
        # 与 user_profile 同构, 但按 project_key(工作区绝对路径, 与
        # session_workspace_bindings/projects 注册表同源)分组, 冻结快照仅在
        # 会话绑定同一项目时注入 system prompt。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS project_profile (
                id TEXT PRIMARY KEY,
                project_key TEXT NOT NULL,
                content TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'convention',
                importance INTEGER DEFAULT 5 CHECK (importance BETWEEN 1 AND 10),
                source TEXT NOT NULL DEFAULT 'manual',
                created_at INTEGER NOT NULL,
                updated_at INTEGER,
                invalidated_at INTEGER DEFAULT 0,
                supersedes_id TEXT
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_project_profile_key
            ON project_profile(project_key)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_project_profile_importance
            ON project_profile(project_key, importance DESC)
        """)

        # Office 文档表 (Phase 1, plan §4.1.2 step 10)
        # Stores metadata for .pptx/.docx/.xlsx documents in user workspaces.
        # Actual files live in <workspace>/office/<doc_type>/<id>/ on disk.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS office_documents (
                id TEXT PRIMARY KEY,
                workspace_path TEXT NOT NULL,
                doc_type TEXT NOT NULL,
                original_filename TEXT,
                generated_filename TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                metadata TEXT
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_office_docs_workspace "
            "ON office_documents(workspace_path)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_office_docs_created "
            "ON office_documents(created_at DESC)"
        )

        # M0 Task 3: idempotent migration — add derived_from / archived_at
        # columns for legacy DBs that pre-date the Chat-native Office plan.
        # ``derived_from`` records the source document id for edited/copied
        # docs; ``archived_at`` (ms epoch) hides soft-deleted rows from
        # list_documents(include_archived=False). Both nullable so existing
        # rows remain valid.
        cursor.execute("PRAGMA table_info(office_documents)")
        _office_columns = {row["name"] for row in cursor.fetchall()}
        if "derived_from" not in _office_columns:
            cursor.execute("ALTER TABLE office_documents ADD COLUMN derived_from TEXT")
        if "archived_at" not in _office_columns:
            cursor.execute("ALTER TABLE office_documents ADD COLUMN archived_at INTEGER")
        # Persist the migration immediately so a crash between this point
        # and the final commit at the end of init_db doesn't leave the
        # schema half-migrated for the next process.
        conn.commit()

        # Session-workspace binding table (M1, plan §4.1.2 step 11).
        # Maps a chat session id to the active workspace directory. A
        # session has AT MOST ONE active (revoked_at IS NULL) binding; the
        # ``generation`` column is bumped on every rebind so concurrent
        # callers can detect stale references. ``revoked_at`` is set when
        # the binding is explicitly torn down (workspace change, session
        # deletion, etc.) and the row is left as a tombstone for audit.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS session_workspace_bindings (
                session_id TEXT PRIMARY KEY,
                workspace_path TEXT NOT NULL,
                generation INTEGER NOT NULL DEFAULT 1,
                activated_at INTEGER NOT NULL,
                revoked_at INTEGER NULL,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_session_workspace_active "
            "ON session_workspace_bindings(session_id, revoked_at)"
        )
        conn.commit()

        # Session worktree registry (会话级 worktree 模式, 2026-09-18).
        # 记录 sage 为会话创建的 git worktree（对标 Claude Code per-session
        # worktree）。会话的"当前生效目录"仍由 session_workspace_bindings 承
        # 载；本表回答"这个会话/项目下有哪些 worktree、分支叫什么、是否已合并"
        # —— 供 picker 列表、合并与清理使用。status: active | merged | discarded。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS session_worktrees (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                repo_root TEXT NOT NULL,
                worktree_path TEXT NOT NULL UNIQUE,
                branch_name TEXT,
                base_ref TEXT NOT NULL DEFAULT 'HEAD',
                status TEXT NOT NULL DEFAULT 'active',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_session_worktrees_session "
            "ON session_worktrees(session_id, created_at DESC)"
        )
        conn.commit()

        # Projects registry (项目模块 P1, 2026-09-13). 用户在侧边栏显式
        # 登记的项目目录清单（对标 Cursor Recent Workspaces / Claude Code
        # 项目 → 会话归属）。行独立于会话存在：登记过的目录即使还没有
        # 任何会话绑定也保留。path 存 validate_workspace 规范化后的绝对
        # 路径并 UNIQUE —— 重复登记同一目录是幂等的（只刷新
        # last_opened_at，不新增行）。会话与项目的归属关系不落在本表，
        # 复用 session_workspace_bindings 的活跃绑定（workspace_path 相等）。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                path TEXT UNIQUE,
                name TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                last_opened_at INTEGER NOT NULL
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_projects_recent "
            "ON projects(last_opened_at DESC)"
        )
        # P8 (2026-09-15): wiki recents 迁移到注册表——intent 保存最近一次
        # 登记意图（"create"|"open"），NULL = 非 wiki 来源（侧栏登记），
        # 读侧映射为 "open"。幂等迁移，旧库/旧行兼容（NULL 允许）。
        cursor.execute("PRAGMA table_info(projects)")
        _projects_columns = {row["name"] for row in cursor.fetchall()}
        if "intent" not in _projects_columns:
            cursor.execute("ALTER TABLE projects ADD COLUMN intent TEXT")
        # M3 (2026-09-15): 项目概览元数据——description 短描述、instructions
        # 项目指令（注入 system prompt）。幂等迁移，旧行 NULL 允许。
        if "description" not in _projects_columns:
            cursor.execute("ALTER TABLE projects ADD COLUMN description TEXT")
        if "instructions" not in _projects_columns:
            cursor.execute("ALTER TABLE projects ADD COLUMN instructions TEXT")
        # Allowed paths (2026-09-17): 项目级额外允许访问的路径规则。JSON 数组
        # 存储通配符路径字符串（如 "~/Documents/**"）。默认空数组 '[]'。
        if "allowed_paths" not in _projects_columns:
            cursor.execute(
                "ALTER TABLE projects ADD COLUMN allowed_paths TEXT DEFAULT '[]'"
            )
        # 2026-10-29: 两级分类子类型 + AI 初始化状态（幂等迁移，旧行 NULL 允许）。
        if "project_sub_type" not in _projects_columns:
            cursor.execute("ALTER TABLE projects ADD COLUMN project_sub_type TEXT")
        if "bootstrap_state" not in _projects_columns:
            cursor.execute("ALTER TABLE projects ADD COLUMN bootstrap_state TEXT")
        # 2026-11-07: 项目生命周期状态（工作台总览页「活跃/归档」）。
        # 幂等迁移，旧行默认 active。
        if "status" not in _projects_columns:
            cursor.execute(
                "ALTER TABLE projects ADD COLUMN status TEXT NOT NULL DEFAULT 'active'"
            )
        # Project type classification (2026-09-24): 项目类型分类系统。
        # project_type 区分编码/科研/事务/个人项目，决定可用工具集和约束模板。
        # vcs_mode 控制版本管理策略（git/builtin/svn）。detected_type 保存自动
        # 检测结果（不覆盖用户手动选择的 project_type）。project_stage 跟踪项目
        # 所处阶段（按类型有不同枚举值）。旧行兼容（NULL 允许）。
        if "project_type" not in _projects_columns:
            cursor.execute("ALTER TABLE projects ADD COLUMN project_type TEXT")
        if "project_stage" not in _projects_columns:
            cursor.execute("ALTER TABLE projects ADD COLUMN project_stage TEXT")
        if "vcs_mode" not in _projects_columns:
            cursor.execute(
                "ALTER TABLE projects ADD COLUMN vcs_mode TEXT DEFAULT 'builtin'"
            )
        if "detected_type" not in _projects_columns:
            cursor.execute("ALTER TABLE projects ADD COLUMN detected_type TEXT")
        # Project playbook (2026-10-31): 项目规程状态 JSON——当前阶段、阶段历史、
        # 豁免项、忽略建议与手动勾选。幂等迁移，旧行 NULL 允许。
        if "playbook_state" not in _projects_columns:
            cursor.execute("ALTER TABLE projects ADD COLUMN playbook_state TEXT")
        conn.commit()

        # 2026-12-20: projects.path 改为可空 UNIQUE（虚拟项目没有工作目录）。
        # SQLite 无法 ALTER 去掉 NOT NULL，只能在保留全部列与 id 的前提下重建表。
        cursor.execute("PRAGMA table_info(projects)")
        _projects_info = cursor.fetchall()
        _path_notnull = any(
            row["name"] == "path" and int(row["notnull"] or 0) == 1
            for row in _projects_info
        )
        if _path_notnull:
            _fk_was_on = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
            conn.execute("PRAGMA foreign_keys=OFF")
            try:
                cursor.execute("DROP TABLE IF EXISTS projects_virtual_migration")
                cursor.execute(
                    """
                    CREATE TABLE projects_virtual_migration (
                        id TEXT PRIMARY KEY,
                        path TEXT UNIQUE,
                        name TEXT NOT NULL,
                        created_at INTEGER NOT NULL,
                        last_opened_at INTEGER NOT NULL,
                        intent TEXT,
                        description TEXT,
                        instructions TEXT,
                        allowed_paths TEXT DEFAULT '[]',
                        project_sub_type TEXT,
                        bootstrap_state TEXT,
                        status TEXT NOT NULL DEFAULT 'active',
                        project_type TEXT,
                        project_stage TEXT,
                        vcs_mode TEXT DEFAULT 'builtin',
                        detected_type TEXT,
                        playbook_state TEXT,
                        parent_id TEXT,
                        discovery_source TEXT
                    )
                    """
                )
                cursor.execute(
                    """
                    INSERT INTO projects_virtual_migration (
                        id, path, name, created_at, last_opened_at, intent,
                        description, instructions, allowed_paths, project_sub_type,
                        bootstrap_state, status, project_type, project_stage,
                        vcs_mode, detected_type, playbook_state, parent_id,
                        discovery_source
                    )
                    SELECT id, path, name, created_at, last_opened_at, intent,
                           description, instructions, allowed_paths, project_sub_type,
                           bootstrap_state, status, project_type, project_stage,
                           vcs_mode, detected_type, playbook_state, parent_id,
                           discovery_source
                    FROM projects
                    """
                )
                cursor.execute("DROP TABLE projects")
                cursor.execute(
                    "ALTER TABLE projects_virtual_migration RENAME TO projects"
                )
                cursor.execute(
                    "CREATE INDEX IF NOT EXISTS idx_projects_recent "
                    "ON projects(last_opened_at DESC)"
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.execute(
                    "PRAGMA foreign_keys=" + ("ON" if _fk_was_on else "OFF")
                )

        # 2026-12-19: 会话显式归属项目（项目身份与 workspace 绑定解耦）。
        # 仅在列首次创建时按活跃绑定做一次性回填；之后用户移出项目不会在
        # 重启时被工作目录重新“吸回”项目。
        cursor.execute("PRAGMA table_info(sessions)")
        _session_project_columns = {row["name"] for row in cursor.fetchall()}
        if "project_id" not in _session_project_columns:
            cursor.execute(
                "ALTER TABLE sessions ADD COLUMN project_id TEXT "
                "REFERENCES projects(id) ON DELETE SET NULL"
            )
            cursor.execute(
                """
                UPDATE sessions
                SET project_id = (
                    SELECT p.id
                    FROM session_workspace_bindings b
                    JOIN projects p ON p.path = b.workspace_path
                    WHERE b.session_id = sessions.id AND b.revoked_at IS NULL
                    ORDER BY b.generation DESC
                    LIMIT 1
                )
                WHERE project_id IS NULL
                  AND EXISTS (
                      SELECT 1
                      FROM session_workspace_bindings b
                      JOIN projects p ON p.path = b.workspace_path
                      WHERE b.session_id = sessions.id AND b.revoked_at IS NULL
                  )
                """
            )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_project "
            "ON sessions(project_id)"
        )
        conn.commit()

        # Project playbooks (2026-10-31): 项目绑定的规程快照。每次绑定/编辑
        # 生成一个新版本，只有最新版本 active=1；规格完整存快照，内置规程
        # 升级不会改变已绑定项目的行为。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS project_playbooks (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                source TEXT NOT NULL,
                parent_id TEXT,
                spec_json TEXT NOT NULL,
                spec_hash TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_project_playbooks_project "
            "ON project_playbooks(project_id, active, version DESC)"
        )
        conn.commit()

        # Playbook library (2026-10-31): imported/shared playbooks that are not
        # bound to a single project. Deduplicated by canonical spec hash.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS playbook_library (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                source TEXT NOT NULL,
                spec_json TEXT NOT NULL,
                spec_hash TEXT NOT NULL UNIQUE,
                created_at INTEGER NOT NULL
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_playbook_library_recent "
            "ON playbook_library(created_at DESC)"
        )
        conn.commit()

        # Playbook events (2026-11-02): 规程使用埋点，记录绑定/审计/导出/
        # 归类等关键动作供本地统计与调试。写入失败不阻断主流程。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS playbook_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project_id TEXT NOT NULL,
                event TEXT NOT NULL,
                stage TEXT,
                payload_json TEXT NOT NULL DEFAULT '{}',
                created_at INTEGER NOT NULL
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_playbook_events_recent "
            "ON playbook_events(project_id, created_at DESC)"
        )
        conn.commit()

        # Playbook shares (2026-11-03): 规程分享链接，支持通过 token 生成可访
        # 问的 URL 分享规程给其他用户。有效期默认 7 天。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS playbook_shares (
                id TEXT PRIMARY KEY,
                playbook_id TEXT NOT NULL,
                token TEXT NOT NULL UNIQUE,
                expires_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            )
        """)
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_playbook_shares_token "
            "ON playbook_shares(token)"
        )

        # Playbook author conversations (2026-11-14): 对话式规程定制。用户通过
        # 多轮对话让 AI 生成/调整项目阶段，每轮同时保存当时的规程草案快照，
        # 以便回退。status: active | committed | archived。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS playbook_author_conversations (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                messages_json TEXT NOT NULL DEFAULT '[]',
                current_spec_json TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_playbook_author_conversations_project "
            "ON playbook_author_conversations(project_id, updated_at DESC)"
        )
        # Project nesting (2026-11-05): 父项目缓存 + 发现来源。parent_id 是
        # 派生缓存（真相源永远是文件系统路径），扫描时由 workspace_scanner 重新
        # 计算并写入。discovery_source 标记子项目被发现的方式（manual/template/
        # context_file），供 UI 展示来源徽章。旧行兼容（NULL 允许）。
        if "parent_id" not in _projects_columns:
            cursor.execute("ALTER TABLE projects ADD COLUMN parent_id TEXT")
        if "discovery_source" not in _projects_columns:
            cursor.execute(
                "ALTER TABLE projects ADD COLUMN discovery_source TEXT"
            )
        # File references (2026-11-05 P5): 项目内虚拟路径别名 → 真实目标。
        # rel_path 是项目内可见位置（POSIX 风格、无前导斜杠），target_path
        # 是绝对路径（可指向工作区外，经 _enforce_workspace 第 3 层放行只读）。
        # kind: file | directory | symlink。UNIQUE(project_id, rel_path) 防重。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS file_references (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                alias_name TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                target_path TEXT NOT NULL,
                kind TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(project_id, rel_path)
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_file_references_project "
            "ON file_references(project_id)"
        )
        conn.commit()

        # Project constraints (2026-09-24): 结构化项目约束，替代纯文本
        # instructions。按类别分类（coding_style/security/testing 等），支持
        # 触发模式匹配（glob）和优先级排序。注入到系统提示词影响 AI 行为。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS project_constraints (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                category TEXT NOT NULL,
                content TEXT NOT NULL,
                trigger_pattern TEXT,
                priority INTEGER NOT NULL DEFAULT 5,
                enabled INTEGER NOT NULL DEFAULT 1,
                source TEXT NOT NULL DEFAULT 'user',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_project_constraints_project "
            "ON project_constraints(project_id, enabled)"
        )
        cursor.execute("PRAGMA table_info(project_constraints)")
        _constraint_columns = {row["name"] for row in cursor.fetchall()}
        if "source" not in _constraint_columns:
            cursor.execute(
                "ALTER TABLE project_constraints ADD COLUMN source TEXT NOT NULL DEFAULT 'user'"
            )
        conn.commit()

        # Project milestones (2026-09-24): 项目里程碑追踪。按项目类型有不
        # 同的阶段枚举（coding: planning→deployment, research: proposal→
        # submission, business: initiation→closure）。支持到期日和完成状态。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS project_milestones (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT,
                stage TEXT,
                due_date TEXT,
                completed_at INTEGER,
                status TEXT NOT NULL DEFAULT 'pending',
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                parent_id TEXT,
                estimated_days REAL,
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
                FOREIGN KEY (parent_id) REFERENCES project_milestones(id) ON DELETE SET NULL
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_project_milestones_project "
            "ON project_milestones(project_id, status)"
        )
        conn.commit()

        # M3 (2026-09-15): 项目资料表——用户显式添加的参考资料，注入 system
        # prompt 供上下文使用。status 三态: pending_index (待索引，保留给
        # 未来异步索引) / ready (已生效可注入，add() 默认) / failed (索引
        # 失败)。content_hash 用于 project+hash
        # 去重（同内容重复添加返回已有行）。source_message_id 可选，记录来源
        # 消息（save-answer 场景）。wiki_page_path 指向索引后的 wiki 页面路径。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS project_materials (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                source_message_id TEXT,
                content_hash TEXT NOT NULL,
                content TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending_index',
                wiki_page_path TEXT,
                error_message TEXT,
                created_at INTEGER NOT NULL,
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_project_materials_project "
            "ON project_materials(project_id, created_at DESC)"
        )
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_project_materials_dedup "
            "ON project_materials(project_id, content_hash)"
        )
        conn.commit()

        # P0 backfill 已移除 (M4, 2026-10-12): 语义索引管线接入后，
        # project_materials 的 status 由 ProjectMaterialIndexer 管理
        # (pending_index → ready/failed)。此处不再回填 pending_index 为 ready。
        # 迁移 v7 标记此变更。

        # Office self-check history (round-3 Office parity, N4). Every
        # office write that produces a self_check readback (create / update
        # / apply / archive / restore / snapshot_restore) appends one audit
        # row so the doc detail view can replay the verification timeline.
        # ``doc_id`` is "" for unmanaged writes (legacy output_dir /
        # file_path paths) — pure audit trail no managed query matches.
        # Additive + idempotent, same pattern as office_documents above.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS office_self_checks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL,
                action TEXT NOT NULL,
                ok INTEGER NOT NULL,
                summary TEXT,
                created_at INTEGER NOT NULL
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_office_self_checks_doc "
            "ON office_self_checks(doc_id, created_at)"
        )

        # M2.5: 格式规范书库 — 每行是一份从说明文件（Word/PDF/Markdown 等）
        # 提取的规则包元数据，与 word_rulepacks 文件系统 JSON 一对一关联。
        # 支持工作区默认绑定（is_default）+ 文档级绑定（office_documents.active_spec_id）。
        # Additive + idempotent, 同 office_documents 迁移模式.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS office_spec_documents (
                id TEXT PRIMARY KEY,
                workspace_path TEXT NOT NULL,
                name TEXT NOT NULL,
                source_file_path TEXT,
                source_content_hash TEXT,
                rulepack_id TEXT NOT NULL,
                is_default INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_office_spec_workspace "
            "ON office_spec_documents(workspace_path)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_office_spec_default "
            "ON office_spec_documents(workspace_path, is_default)"
        )

        # M2 (2026-11-23): Word 样式模板库 — 每行是一份可复用的生成侧样式
        # 画像快照（WordFormatSpec JSON）。规则包后续修改不会静默改写已保存
        # 模板；source_kind ∈ preset/rulepack/manual + source_ref 保留溯源。
        # Additive + idempotent, 同 office_spec_documents 迁移模式.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS office_style_templates (
                id TEXT PRIMARY KEY,
                workspace_path TEXT NOT NULL,
                name TEXT NOT NULL,
                format_spec TEXT NOT NULL,
                source_kind TEXT NOT NULL DEFAULT 'manual',
                source_ref TEXT,
                is_default INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_office_style_tpl_workspace "
            "ON office_style_templates(workspace_path)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_office_style_tpl_default "
            "ON office_style_templates(workspace_path, is_default)"
        )

        # M2.5: 文档 → 规范书绑定列（可空，NULL = 跟随工作区默认）.
        # 幂等迁移，复用 derived_from/archived_at 的 PRAGMA 模式.
        cursor.execute("PRAGMA table_info(office_documents)")
        _office_spec_columns = {row["name"] for row in cursor.fetchall()}
        if "active_spec_id" not in _office_spec_columns:
            cursor.execute(
                "ALTER TABLE office_documents ADD COLUMN active_spec_id TEXT"
            )

        # M3: AI 审校历史 — 每次 AI 审校运行追加一行，记录使用的规范书、
        # LLM 模型、问题数、耗时、token 用量，便于追溯与成本可见.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS office_ai_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL,
                spec_id TEXT,
                model TEXT,
                scope TEXT NOT NULL,
                issue_count INTEGER NOT NULL DEFAULT 0,
                summary TEXT,
                duration_ms INTEGER,
                prompt_tokens INTEGER,
                completion_tokens INTEGER,
                created_at INTEGER NOT NULL
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_office_ai_reviews_doc "
            "ON office_ai_reviews(doc_id, created_at)"
        )
        conn.commit()

        # 进化日志表
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS evolution_log (
                id TEXT PRIMARY KEY,
                evolution_type TEXT NOT NULL,
                description TEXT NOT NULL,
                before_state TEXT,
                after_state TEXT,
                trigger_type TEXT,
                trigger_condition TEXT,
                status TEXT DEFAULT 'pending',
                error_message TEXT,
                tokens_used INTEGER,
                duration_ms INTEGER,
                metrics_json TEXT,
                created_at INTEGER NOT NULL,
                completed_at INTEGER
            )
        """)
        # P0-1 进化日志结构化: 老库补三列。duration_ms 是任务耗时,
        # metrics_json 是该次执行的量化指标(JSON 文本),
        # tokens_used 是本次执行的 LLM token 消耗。新装库建表已含。
        # 同款双进程防御: try/except 包住 ALTER(两个 worktree 共用同一
        # data/sage.db 时可能同时执行 ALTER)。
        cursor.execute("PRAGMA table_info(evolution_log)")
        _evo_cols = [row["name"] for row in cursor.fetchall()]
        for _evo_col, _evo_type in (
            ("duration_ms", "INTEGER"),
            ("metrics_json", "TEXT"),
            ("tokens_used", "INTEGER"),
        ):
            if _evo_col not in _evo_cols:
                try:
                    cursor.execute(f"ALTER TABLE evolution_log ADD COLUMN {_evo_col} {_evo_type}")
                    conn.commit()
                except sqlite3.OperationalError:
                    pass

        # P0-3 召回事件流: 每次检索落一行(变体 / 权重 / 结果数 / 反馈)。
        # query_hash 与 adapter 选 A/B 变体同口径(md5(query)), 否则变体
        # 与 hash 对不上, 实验无法复现。user_feedback 由前端回填。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS memory_recall_log (
                id TEXT PRIMARY KEY,
                query_hash TEXT NOT NULL,
                session_id TEXT,
                variant TEXT,
                weights_json TEXT,
                result_count INTEGER,
                user_feedback TEXT,
                created_at INTEGER NOT NULL
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_memory_recall_log_created
            ON memory_recall_log(created_at)
        """)

        # 工具使用记录表
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS tool_usage (
                id TEXT PRIMARY KEY,
                session_id TEXT,
                message_id TEXT,
                tool_name TEXT NOT NULL,
                tool_args TEXT,
                tool_result TEXT,
                status TEXT DEFAULT 'success',
                error_message TEXT,
                duration_ms INTEGER,
                created_at INTEGER NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE SET NULL,
                FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE SET NULL
            )
        """)

        # 产物表:追踪 AI 工具调用(write_file)生成的文件
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS artifacts (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                tool_call_id TEXT,
                path TEXT NOT NULL,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                size INTEGER DEFAULT 0, workspace_path TEXT, format_spec TEXT,
                created_at INTEGER NOT NULL
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_artifacts_session
            ON artifacts(session_id, created_at DESC)
        """)

        # Phase 2 M2 (2026-09-15): 产物版本历史 —— 每次 AI 编辑或手动修改
        # 生成一个快照，支持回滚到任意历史版本。快照内容存文件系统（避免
        # SQLite 大文本性能问题），元数据存此表。单产物最多 100 版本。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS artifact_versions (
                artifact_id TEXT NOT NULL,
                version_num INTEGER NOT NULL,
                content_hash TEXT NOT NULL,
                snapshot_path TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                note TEXT,
                PRIMARY KEY (artifact_id, version_num),
                FOREIGN KEY (artifact_id) REFERENCES artifacts(id) ON DELETE CASCADE
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_artifact_versions_artifact
            ON artifact_versions(artifact_id, version_num DESC)
        """)

        # B4 (2026-09-09): 会话 todo 清单持久化 —— todo_write 全量替换时
        # write-through，重启/重开会话后任务板可恢复（此前纯内存，重启即失）。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS session_todos (
                session_id TEXT PRIMARY KEY,
                todos_json TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)

        # C2 (2026-09-09): 权限审批决策历史 —— 此前审批只在内存 gate 里，
        # 应答后无任何持久痕迹（仅 remember 规则写 settings）。本表记录每次
        # 决策（gui 批准/拒绝、超时 default-deny、auto 模式自动放行），
        # 支撑事后审计与信任面回溯。run/task 可空（主会话审批无编排归属）。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS approval_decisions (
                id TEXT PRIMARY KEY,
                request_id TEXT,
                session_id TEXT,
                run_id TEXT,
                task_id TEXT,
                tool_name TEXT NOT NULL,
                args_summary TEXT,
                risk TEXT,
                approved INTEGER NOT NULL,
                answered_by TEXT NOT NULL,
                created_at INTEGER,
                latency_ms INTEGER,
                decided_at INTEGER NOT NULL
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_approval_decisions_session
            ON approval_decisions(session_id, created_at DESC)
        """)

        # L8 用量事件表 (对标增强第二轮批次 C): 每次成功 LLM 调用一行,
        # 支撑会话级用量/成本显示 (U14) 与花费限额 (F5)。内存 tracker
        # (usage_tracker) 重启即失, 此表为持久事实源。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS usage_events (
                id TEXT PRIMARY KEY,
                session_id TEXT,
                model TEXT NOT NULL,
                prompt_tokens INTEGER NOT NULL,
                completion_tokens INTEGER NOT NULL,
                total_tokens INTEGER NOT NULL,
                estimated_cost_usd REAL,
                created_at INTEGER NOT NULL,
                cached_tokens INTEGER NOT NULL DEFAULT 0
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_usage_events_session
            ON usage_events(session_id, created_at DESC)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_usage_events_created
            ON usage_events(created_at DESC)
        """)
        # L4 缓存感知记账: 为已有库补 cached_tokens 列（新装库建表已含）
        cursor.execute("PRAGMA table_info(usage_events)")
        _usage_cols = [row["name"] for row in cursor.fetchall()]
        if "cached_tokens" not in _usage_cols:
            cursor.execute(
                "ALTER TABLE usage_events ADD COLUMN cached_tokens INTEGER NOT NULL DEFAULT 0"
            )
            conn.commit()
        # L8 缓存维度拆分 (2026-09-09 PR-A): 把单列 cached_tokens 拆为
        # cache_read + cache_creation 两列——Anthropic cache_read 命中极便宜
        # 而 cache_creation 略贵，合并展示无法判断 prompt cache 利用率。
        # 同时预留流式首字节延迟 (first_token_ms) 与总延迟 (latency_ms) 字段,
        # 后续 PR-C 写 TTFT 可观测性。
        cursor.execute("PRAGMA table_info(usage_events)")
        _usage_cols = [row["name"] for row in cursor.fetchall()]
        if "cache_read_tokens" not in _usage_cols:
            cursor.execute(
                "ALTER TABLE usage_events ADD COLUMN cache_read_tokens INTEGER NOT NULL DEFAULT 0"
            )
            conn.commit()
        if "cache_creation_tokens" not in _usage_cols:
            cursor.execute(
                "ALTER TABLE usage_events ADD COLUMN cache_creation_tokens INTEGER NOT NULL DEFAULT 0"
            )
            conn.commit()
        if "first_token_ms" not in _usage_cols:
            cursor.execute(
                "ALTER TABLE usage_events ADD COLUMN first_token_ms INTEGER"
            )
            conn.commit()
        if "latency_ms" not in _usage_cols:
            cursor.execute(
                "ALTER TABLE usage_events ADD COLUMN latency_ms INTEGER"
            )
            conn.commit()
        # Task 5 (2026-09-15): model catalog endpoint identity and price snapshot.
        # Nullable columns — old records keep NULL, only new records get values.
        cursor.execute("PRAGMA table_info(usage_events)")
        _usage_cols = [row["name"] for row in cursor.fetchall()]
        if "endpoint_id" not in _usage_cols:
            cursor.execute(
                "ALTER TABLE usage_events ADD COLUMN endpoint_id TEXT"
            )
            conn.commit()
        if "price_snapshot" not in _usage_cols:
            cursor.execute(
                "ALTER TABLE usage_events ADD COLUMN price_snapshot TEXT"
            )
            conn.commit()
        # RT23 (round23): task_id 归因列 —— 编排子任务级 token 消耗追踪。
        if "task_id" not in _usage_cols:
            cursor.execute(
                "ALTER TABLE usage_events ADD COLUMN task_id TEXT"
            )
            conn.commit()
        # M4.3b (2026-11-23): run_id 归因列 —— run 级成本汇总/回看。
        # 历史行由 v20 迁移按 task_id + session + 时间窗回填。
        if "run_id" not in _usage_cols:
            cursor.execute(
                "ALTER TABLE usage_events ADD COLUMN run_id TEXT"
            )
            conn.commit()
        # RT25 (round46): 任务级归因查询索引 —— task_usage_since 按
        # (session_id, task_id, created_at) 过滤；无此索引时退化为
        # session 前缀内的全行扫描（BU13/BU17 每终态任务各查一次）。
        # 必须位于 task_id ALTER 之后（旧库先补列再建索引）。
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_usage_events_session_task
            ON usage_events(session_id, task_id, created_at)
        """)
        # M4.3b: run 维度聚合索引（必须位于 run_id ALTER 之后）。
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_usage_events_run
            ON usage_events(run_id, task_id, created_at)
        """)
        # 上下文分类明细快照 (backend/chat/context_breakdown.py) ——
        # JSON: {categories, estimated_total, prompt_tokens, calibrated}。
        if "context_breakdown" not in _usage_cols:
            cursor.execute(
                "ALTER TABLE usage_events ADD COLUMN context_breakdown TEXT"
            )
            conn.commit()
        # L8 PR-B (2026-09-09): 用量日聚合表 — 7d/30d 时间范围查询的预聚合层,
        # 避免每次都扫 usage_events 全量。days_bucket 0=今天, 1=昨天 ... 6=6 天前
        # (7d 范围), >=7 即 30d 范围折叠到月聚合。模型维度另算。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS usage_daily_rollups (
                day TEXT NOT NULL,
                scope TEXT NOT NULL,
                model TEXT NOT NULL,
                requests INTEGER NOT NULL DEFAULT 0,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                cached_tokens INTEGER NOT NULL DEFAULT 0,
                cache_read_tokens INTEGER NOT NULL DEFAULT 0,
                cache_creation_tokens INTEGER NOT NULL DEFAULT 0,
                estimated_cost_usd REAL,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (day, scope, model)
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_usage_daily_rollups_scope_day
            ON usage_daily_rollups(scope, day DESC)
        """)
        # Task 5 (2026-09-15): known/unknown request counters on rollup.
        # 让 summary_with_range 能区分"全已知"vs"部分估算", 无需回查 usage_events。
        cursor.execute("PRAGMA table_info(usage_daily_rollups)")
        _rollup_cols = {row["name"] for row in cursor.fetchall()}
        if "known_requests" not in _rollup_cols:
            cursor.execute(
                "ALTER TABLE usage_daily_rollups"
                " ADD COLUMN known_requests INTEGER NOT NULL DEFAULT 0"
            )
        if "unknown_requests" not in _rollup_cols:
            cursor.execute(
                "ALTER TABLE usage_daily_rollups"
                " ADD COLUMN unknown_requests INTEGER NOT NULL DEFAULT 0"
            )

        # Agent 配置表 (PR-3)
        # 4 个默认 agent (primary/researcher/coder/memory_manager) 在 lifespan
        # 启动时由 backend/data/agent_repo.py:AgentRepository.seed_defaults_if_empty 种子化
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agents (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                role TEXT NOT NULL,
                system_prompt TEXT NOT NULL DEFAULT '',
                tools TEXT NOT NULL DEFAULT '[]',
                memory_access TEXT NOT NULL DEFAULT '[]',
                model_config TEXT NOT NULL DEFAULT '{}',
                max_iterations INTEGER NOT NULL DEFAULT 10,
                enabled INTEGER NOT NULL DEFAULT 1,
                description TEXT NOT NULL DEFAULT '',
                skills TEXT NOT NULL DEFAULT '[]',
                knowledge_bindings TEXT NOT NULL DEFAULT '[]',
                memory_policy TEXT NOT NULL DEFAULT '{}',
                persona_ui TEXT NOT NULL DEFAULT '{}',
                permission_mode TEXT NOT NULL DEFAULT 'workspace_write',
                version INTEGER NOT NULL DEFAULT 1,
                source TEXT NOT NULL DEFAULT 'user',
                updated_at INTEGER NOT NULL
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_agents_role ON agents(role)
        """)
        # M1 (2026-11-03) 专家卡扩展字段: 技能允许集 / 知识绑定 / 记忆策略 /
        # 卡片 UI / 权限模式 / 版本 / 来源。新库由上表直接带出；存量库走
        # 幂等 ALTER 补齐。全部带默认值，存量行无需回填。
        cursor.execute("PRAGMA table_info(agents)")
        _agent_columns = {row["name"] for row in cursor.fetchall()}
        for _col, _ddl in (
            ("skills", "ALTER TABLE agents ADD COLUMN skills TEXT NOT NULL DEFAULT '[]'"),
            (
                "knowledge_bindings",
                "ALTER TABLE agents ADD COLUMN knowledge_bindings TEXT NOT NULL DEFAULT '[]'",
            ),
            (
                "memory_policy",
                "ALTER TABLE agents ADD COLUMN memory_policy TEXT NOT NULL DEFAULT '{}'",
            ),
            (
                "persona_ui",
                "ALTER TABLE agents ADD COLUMN persona_ui TEXT NOT NULL DEFAULT '{}'",
            ),
            (
                "permission_mode",
                "ALTER TABLE agents ADD COLUMN permission_mode TEXT NOT NULL DEFAULT 'workspace_write'",
            ),
            ("version", "ALTER TABLE agents ADD COLUMN version INTEGER NOT NULL DEFAULT 1"),
            ("source", "ALTER TABLE agents ADD COLUMN source TEXT NOT NULL DEFAULT 'user'"),
        ):
            if _col not in _agent_columns:
                cursor.execute(_ddl)

        # M4-T3 (2026-11-05) 专家人设版本快照 + 评测记录。
        # 与 v12 migration 镜像：新库由 DDL 直接建出，老库由 migration 补齐。
        # 表结构见 docs/plans/2026-11-05_m4-distribution-quality.md §3.3。
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_versions (
                agent_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                profile TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT 'update',
                created_at INTEGER NOT NULL,
                PRIMARY KEY (agent_id, version)
            )
            """
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_versions_agent "
            "ON agent_versions(agent_id, version DESC)"
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_eval_runs (
                id TEXT PRIMARY KEY,
                agent_id TEXT NOT NULL,
                template_id TEXT,
                created_at INTEGER NOT NULL,
                report TEXT NOT NULL
            )
            """
        )

        # 语义记忆表（用于 FTS5 全文搜索）
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS memories_semantic (
                id TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                title TEXT,
                summary TEXT,
                tags TEXT DEFAULT '[]',
                created_at INTEGER NOT NULL,
                scope TEXT DEFAULT 'user',
                project_key TEXT,
                invalid_at INTEGER,
                supersedes_id TEXT
            )
        """)
        # P1 (2026-09-18) 记忆作用域轴，同 memories_episodic。
        cursor.execute("PRAGMA table_info(memories_semantic)")
        _semantic_columns = {row["name"] for row in cursor.fetchall()}
        if "scope" not in _semantic_columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN scope TEXT DEFAULT 'user'"
            )
        if "project_key" not in _semantic_columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN project_key TEXT"
            )
        # P3 (2026-09-20) 时间有效区，同 memories_episodic。
        if "invalid_at" not in _semantic_columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN invalid_at INTEGER"
            )
        if "supersedes_id" not in _semantic_columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN supersedes_id TEXT"
            )
        # M3 (2026-11-04): 记忆专家维度，同 memories_episodic。
        if "agent_id" not in _semantic_columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN agent_id TEXT"
            )
        # 2026-11-17 记忆详情化：结构化标题，同 memories_episodic。
        if "title" not in _semantic_columns:
            cursor.execute(
                "ALTER TABLE memories_semantic ADD COLUMN title TEXT"
            )
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_semantic_scope_project
            ON memories_semantic(scope, project_key)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_semantic_agent
            ON memories_semantic(agent_id, scope, project_key)
        """)

        # FTS5 独立虚拟表用于语义记忆全文搜索（jieba 分词文本）。
        # 不再使用 external-content 模式与同步触发器（历史 malformed 根因，详见
        # ensure_semantic_fts_schema docstring）：写入路径由 SemanticMemory 在
        # Python 侧显式同步（单一事实来源），此处负责结构检测 + 完整性自愈。
        fts_rebuilt = ensure_semantic_fts_schema(conn)

        # 记忆进化日志表（预留）
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS memories_evolution_log (
                id TEXT PRIMARY KEY,
                memory_type TEXT NOT NULL,
                memory_id TEXT NOT NULL,
                operation TEXT NOT NULL,
                before_content TEXT,
                after_content TEXT,
                reason TEXT,
                created_at INTEGER NOT NULL
            )
        """)

        # Task 4.5: 记忆级用户反馈（👍/👎）。一条记忆一条最新反馈，
        # id = "{memory_type}:{memory_id}" 做 upsert 主键 —— 省掉额外唯一索引，
        # 且同时兼容 py3.8 捆绑的旧版 SQLite（不依赖 ON CONFLICT 语法）。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS memories_feedback (
                id TEXT PRIMARY KEY,
                memory_id TEXT NOT NULL,
                memory_type TEXT NOT NULL,
                feedback TEXT NOT NULL,
                reason TEXT,
                created_at INTEGER NOT NULL
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_mem_feedback_memory
            ON memories_feedback(memory_id, memory_type)
        """)

        # 工作记忆快照表（持久化 WorkingMemory 的 deque 内容）
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS working_memory_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                tokens INTEGER NOT NULL DEFAULT 0,
                timestamp REAL NOT NULL,
                created_at INTEGER NOT NULL
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_wm_snapshot_session
            ON working_memory_snapshot(session_id)
        """)

        # ==================== 多智能体协调层表 ====================
        # Phase 1: 任务/Lane/Team/事件 持久化

        # Phase 3 (2026-09-19): 老表改名 —— 消除与 orch_tasks / orch_runs 的命名
        # 混淆，并解除老索引名 idx_orch_tasks_status 与 orch_tasks 同名索引的冲突
        # （SQLite 索引名全局唯一，CREATE INDEX IF NOT EXISTS 遇同名会静默跳过
        # → orch_tasks.status 索引长期缺失，按 status 查询退化为全表扫描）。
        # 已部署用户 DB 经 RENAME 迁移（SQLite 自动更新其他表对它的 FK 引用）；
        # 全新安装直接建新名表，本块为 no-op。
        cursor.execute(
            "SELECT COUNT(*) FROM sqlite_master "
            "WHERE type='table' AND name='orchestration_tasks'"
        )
        _legacy_tasks_exists = cursor.fetchone()[0] > 0
        cursor.execute(
            "SELECT COUNT(*) FROM sqlite_master "
            "WHERE type='table' AND name='orch_plan_tasks'"
        )
        _plan_tasks_exists = cursor.fetchone()[0] > 0
        if _legacy_tasks_exists and not _plan_tasks_exists:
            cursor.execute("ALTER TABLE orchestration_tasks RENAME TO orch_plan_tasks")
            # RENAME 保留原索引名（仍与 orch_tasks 的索引同名）→ 先释放名字，
            # 让下方 CREATE INDEX 重建为 idx_orch_plan_tasks_* 与 idx_orch_tasks_status。
            cursor.execute("DROP INDEX IF EXISTS idx_orch_tasks_status")
            cursor.execute("DROP INDEX IF EXISTS idx_orch_tasks_team")
        cursor.execute(
            "SELECT COUNT(*) FROM sqlite_master "
            "WHERE type='table' AND name='orchestration_teams'"
        )
        _legacy_teams_exists = cursor.fetchone()[0] > 0
        cursor.execute(
            "SELECT COUNT(*) FROM sqlite_master "
            "WHERE type='table' AND name='orch_plan_teams'"
        )
        _plan_teams_exists = cursor.fetchone()[0] > 0
        if _legacy_teams_exists and not _plan_teams_exists:
            cursor.execute("ALTER TABLE orchestration_teams RENAME TO orch_plan_teams")
            cursor.execute("DROP INDEX IF EXISTS idx_orch_teams_status")

        # 任务表（Phase 3 改名：orchestration_tasks → orch_plan_tasks）
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS orch_plan_tasks (
                task_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                task_type TEXT NOT NULL DEFAULT 'general',
                status TEXT NOT NULL DEFAULT 'created',
                priority INTEGER NOT NULL DEFAULT 0,
                executor_type TEXT NOT NULL DEFAULT 'agent',
                parameters TEXT NOT NULL DEFAULT '{}',
                packet TEXT,
                blocks TEXT NOT NULL DEFAULT '[]',
                blocked_by TEXT NOT NULL DEFAULT '[]',
                result TEXT,
                created_at INTEGER NOT NULL,
                started_at INTEGER,
                completed_at INTEGER,
                team_id TEXT
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_orch_plan_tasks_status
            ON orch_plan_tasks(status)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_orch_plan_tasks_team
            ON orch_plan_tasks(team_id)
        """)


        # Team 表（工作流分组；Phase 3 改名：orchestration_teams → orch_plan_teams）
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS orch_plan_teams (
                team_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                task_ids TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'created',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                metadata TEXT NOT NULL DEFAULT '{}'
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_orch_plan_teams_status
            ON orch_plan_teams(status)
        """)

        # ==================== 双轨合并 Phase 1 (P0, 2026-09-19) ====================
        # orch_lanes / orch_lane_events 是新命名空间的 lane 持久化层，字段与老
        # orchestration_lanes / orchestration_lane_events 同形。无 FK：Phase 1
        # 与计划层表共存期 orch_plan_tasks 与 orch_tasks 并存，强 FK 会限制 lane
        # 关联的灵活性。Phase 5 清理老表时评估是否加 FK 指向 orch_tasks。
        #
        # 数据迁移（下方紧随的 INSERT OR IGNORE 块）：把老表存量一次性复制到
        # 新表，让既有用户的 lane 历史在 GET /orchestration/lanes 等接口下仍可见。
        # 幂等且 fail-open —— 老表不存在（全新安装）时静默跳过。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS orch_lanes (
                lane_id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                agent_id TEXT,
                status TEXT NOT NULL DEFAULT 'created',
                created_at INTEGER NOT NULL,
                started_at INTEGER,
                completed_at INTEGER,
                worktree TEXT,
                heartbeat TEXT,
                error TEXT,
                permission_preset TEXT NOT NULL DEFAULT 'implement',
                metadata TEXT NOT NULL DEFAULT '{}'
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_orch_lanes_by_task "
            "ON orch_lanes(task_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_orch_lanes_by_status "
            "ON orch_lanes(status)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_orch_lanes_by_agent "
            "ON orch_lanes(agent_id)"
        )

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS orch_lane_events (
                event_id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                lane_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                agent_id TEXT,
                timestamp INTEGER NOT NULL,
                provenance TEXT NOT NULL DEFAULT 'LiveLane',
                metadata TEXT NOT NULL DEFAULT '{}'
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_orch_lane_events_by_lane "
            "ON orch_lane_events(lane_id, timestamp)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_orch_lane_events_by_task "
            "ON orch_lane_events(task_id)"
        )

        # 老表存量迁移（幂等 INSERT OR IGNORE；老表保留不删以便回滚）。
        # 老表由早期版本创建，仅旧库存在 —— 全新安装下两块 SELECT 会抛
        # no such table，被 except 吞掉（fail-open，不阻塞启动）。
        try:
            # 旧版 orchestration_lanes（早期 schema）可能没有后续增加的
            # permission_preset/metadata 列。先幂等补列，再复制，避免首个 SELECT
            # 因 no such column 中断并连带跳过 lane events 迁移。
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name='orchestration_lanes'"
            )
            if cursor.fetchone() is not None:
                cursor.execute("PRAGMA table_info(orchestration_lanes)")
                _legacy_lane_cols = {row["name"] for row in cursor.fetchall()}
                if "permission_preset" not in _legacy_lane_cols:
                    cursor.execute(
                        "ALTER TABLE orchestration_lanes ADD COLUMN "
                        "permission_preset TEXT NOT NULL DEFAULT 'implement'"
                    )
                if "metadata" not in _legacy_lane_cols:
                    cursor.execute(
                        "ALTER TABLE orchestration_lanes ADD COLUMN "
                        "metadata TEXT NOT NULL DEFAULT '{}'"
                    )
            cursor.execute(
                """
                INSERT OR IGNORE INTO orch_lanes
                (lane_id, task_id, agent_id, status, created_at, started_at,
                 completed_at, worktree, heartbeat, error, permission_preset,
                 metadata)
                SELECT lane_id, task_id, agent_id, status, created_at, started_at,
                       completed_at, worktree, heartbeat, error, permission_preset,
                       metadata
                FROM orchestration_lanes
                """
            )
            cursor.execute(
                """
                INSERT OR IGNORE INTO orch_lane_events
                (event_id, event_type, lane_id, task_id, agent_id, timestamp,
                 provenance, metadata)
                SELECT event_id, event_type, lane_id, task_id, agent_id, timestamp,
                       provenance, metadata
                FROM orchestration_lane_events
                """
            )
        except Exception as exc:  # noqa: BLE001 — 旧库无老表属正常
            logger.debug("lane 老表存量迁移跳过: %s", exc)

        # ==================== Background Review 表 ====================
        # Task 4 of 2026-08-02-background-review:
        # review_events 与 skill_drafts 表放在主初始化路径, 确保任何进程启动
        # 时都可用, 无需依赖 ReviewQueue 自己的 _initialize_db。

        # review_events 表：审查事件队列表。
        # ReviewQueue 入队/出队的持久化载体，与其初始化 schema 保持一致。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS review_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trigger_type TEXT NOT NULL,
                session_id TEXT NOT NULL,
                context TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at INTEGER NOT NULL,
                processed_at INTEGER,
                error_message TEXT
            )
        """)

        # skill_drafts 表：Background Review 生成的候选技能记录。
        # 草稿经用户审阅后，再决定是否写入 skills 表。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS skill_drafts (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT NOT NULL,
                when_to_use TEXT NOT NULL,
                content TEXT NOT NULL,
                trigger_type TEXT NOT NULL,
                source_session_id TEXT,
                source_context TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at INTEGER NOT NULL,
                reviewed_at INTEGER,
                reviewed_by_user_id TEXT
            )
        """)

        # 创建索引
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions(updated_at DESC)"
        )
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_sessions_pinned ON sessions(is_pinned)")
        # M0 (2026-11-03): 会话级专家绑定查询（按专家列出会话）
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_specialist ON sessions(specialist_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, created_at)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_episodic_importance ON memories_episodic(importance DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_episodic_created ON memories_episodic(created_at DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_episodic_session ON memories_episodic(session_id)"
        )
        # fix/security-perf-quickwins (2026-08-09): 补 4 个查询/清理热路径索引,
        # 见 docs/plans/2026-08-09_feature-optimization-proposal.md §1.3a c.
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_episodic_expires ON memories_episodic(expires_at)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_tool_usage_session ON tool_usage(session_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_review_events_status ON review_events(status)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_skill_drafts_status ON skill_drafts(status)"
        )
        # ``skills`` 是历史遗留表；不为新数据库创建，也不为其创建索引。
        # 若用户数据库已有该表，保留原数据，但不再由初始化流程维护其 schema。
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_preferences_category ON preferences(category)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_semantic_created ON memories_semantic(created_at DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_evolution_memory ON memories_evolution_log(memory_id)"
        )

        # Wave 2 P1-4 (2026-08-14): 编排 run / task 持久化表, 供 resume 端点重建 ChatDispatcher。
        # schema 与 spec §4 verbatim, 幂等 (CREATE TABLE IF NOT EXISTS)。
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS orch_runs (
                run_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'running',
                created_at INTEGER NOT NULL,
                plan_json TEXT NOT NULL,
                final_summary TEXT,
                dispatched_at INTEGER,
                original_request TEXT
            )
            """
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_orch_runs_session ON orch_runs(session_id)"
        )
        # Wave 3 A9 (2026-08-14): original_request 列 —— resume plan_override 恢复流
        # 用（前端 resumeRun 要拿原始请求逐字重发）。既有库 ALTER 补列，幂等。
        cursor.execute("PRAGMA table_info(orch_runs)")
        _orch_cols = {row[1] for row in cursor.fetchall()}
        if "original_request" not in _orch_cols:
            cursor.execute("ALTER TABLE orch_runs ADD COLUMN original_request TEXT")
        # Phase 3 (2026-09-06): revision 列 —— CAS 并发控制（steer_subagent 用）。
        # orch_runs/orch_tasks 每次状态变更自增，steer 接口以此作为 expected 比对。
        if "revision" not in _orch_cols:
            cursor.execute(
                "ALTER TABLE orch_runs ADD COLUMN revision INTEGER NOT NULL DEFAULT 0"
            )
        # 2026-11-10: confirmed_at 列 —— 用户确认时间（epoch ms）。
        # confirmRun 端点持久化，会话切换/重启后可恢复锁定态（不依赖内存 Event）。
        if "confirmed_at" not in _orch_cols:
            cursor.execute(
                "ALTER TABLE orch_runs ADD COLUMN confirmed_at INTEGER"
            )
        # 2026-11-24（M4.3b 遗留）: 主键改为复合 (run_id, task_id) —— 计划编号
        # t1..tN 跨 run 复用，单列主键下同会话第二个 run 的同名任务会覆盖第一个
        # run 的行（历史 run 回看任务行缺失）。旧库由迁移 v21 重建升级。
        # 新库直接建全列（与旧库防御 ALTER 收敛后的列集一致）。
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS orch_tasks (
                task_id TEXT NOT NULL,
                run_id TEXT NOT NULL REFERENCES orch_runs(run_id),
                agent_id TEXT NOT NULL,
                goal TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                retry_count INTEGER NOT NULL DEFAULT 0,
                revision INTEGER NOT NULL DEFAULT 0,
                error TEXT,
                output_preview TEXT,
                blocked_by TEXT,
                scratch_dir TEXT,
                started_at INTEGER,
                finished_at INTEGER,
                used_tokens INTEGER,
                duration_ms INTEGER,
                parent_task_id TEXT NULL,
                depth INTEGER NOT NULL DEFAULT 0,
                retry_of TEXT,
                PRIMARY KEY (run_id, task_id)
            )
            """
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_orch_tasks_run ON orch_tasks(run_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_orch_tasks_status ON orch_tasks(status)"
        )
        # Phase 3 (2026-09-06): revision 列回填（已存在的旧库）。幂等。
        cursor.execute("PRAGMA table_info(orch_tasks)")
        _task_cols = {row[1] for row in cursor.fetchall()}
        if "revision" not in _task_cols:
            cursor.execute(
                "ALTER TABLE orch_tasks ADD COLUMN revision INTEGER NOT NULL DEFAULT 0"
            )
        # RT24 (round32): 任务级用量/时长持久化 —— run 历史回看有量化数据
        # （对标 Claude Code 会话历史每 Task tokens）。终态由 dispatcher 写入。
        if "used_tokens" not in _task_cols:
            cursor.execute("ALTER TABLE orch_tasks ADD COLUMN used_tokens INTEGER")
        if "duration_ms" not in _task_cols:
            cursor.execute("ALTER TABLE orch_tasks ADD COLUMN duration_ms INTEGER")

        # 任务层级化 (2026-09-19): 添加 parent_task_id 和 depth 列。
        # 幂等迁移：检查列是否存在，不存在则添加，兼容既有数据库。
        cursor.execute("PRAGMA table_info(orch_tasks)")
        _task_cols = {row[1] for row in cursor.fetchall()}
        if "parent_task_id" not in _task_cols:
            cursor.execute(
                "ALTER TABLE orch_tasks ADD COLUMN parent_task_id TEXT NULL"
            )
        if "depth" not in _task_cols:
            cursor.execute(
                "ALTER TABLE orch_tasks ADD COLUMN depth INTEGER NOT NULL DEFAULT 0"
            )
        # RT26 (round49): 重派来源持久化 —— 历史任务树恢复"重派"徽章。
        # 必须位于 orch_tasks 表创建之后（旧库先建表/补列再 ALTER）。
        if "retry_of" not in _task_cols:
            cursor.execute("ALTER TABLE orch_tasks ADD COLUMN retry_of TEXT")
        # M4.3b (2026-11-23): 金额不入 orch_tasks —— 金额以 usage_events 为
        # 唯一真相源（backend/data/usage_cost_repo.py 按 run_id 聚合）。
        # 2026-11-24 起主键为 (run_id, task_id)，跨 run 行冲突已消除；金额仍
        # 留在账本层，避免与计费口径（含未定价模型）在两张表间漂移。

        # Subagent 实时可观测性 schema (run-events@1.0)。全部 DDL 幂等，兼容旧库。
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS orch_events (
                event_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES orch_runs(run_id),
                seq INTEGER NOT NULL,
                event_type TEXT NOT NULL,
                task_id TEXT,
                lane_id TEXT,
                step_id TEXT,
                agent_id TEXT,
                occurred_at INTEGER NOT NULL,
                producer TEXT NOT NULL,
                producer_generation INTEGER NOT NULL DEFAULT 0,
                payload TEXT NOT NULL,
                visibility TEXT NOT NULL DEFAULT 'user',
                command_id TEXT,
                schema_version TEXT NOT NULL DEFAULT 'run-events@1.0',
                UNIQUE(run_id, seq),
                UNIQUE(command_id)
            )
            """
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_orch_events_run_seq ON orch_events(run_id, seq)"
        )
        # M1 (2026-11-21): 子代理 transcript —— 消息级过程记录（goal /
        # reasoning / assistant / tool_call / tool_result / error），供任务
        # 详情回看；canonical 状态事件仍走 orch_events。写入方为
        # TaskTranscriptRecorder，读取方为 /orch/runs/{run}/tasks/{task}/transcript。
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS orch_task_messages (
                run_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                role TEXT NOT NULL,
                message_type TEXT NOT NULL,
                content TEXT,
                reasoning TEXT,
                tool_name TEXT,
                tool_call_id TEXT,
                tool_args TEXT,
                tool_result TEXT,
                is_error INTEGER NOT NULL DEFAULT 0,
                duration_ms INTEGER,
                created_at INTEGER NOT NULL,
                PRIMARY KEY (run_id, task_id, seq)
            )
            """
        )
        # C3 (2026-09-09): orch_steps 死表退役 —— 表/repo 曾建好但生产路径
        # 零写入，step 事实已由 orch_events 的 task.step.* payload 承载（可
        # after_seq 回放）。存量库中的残留表不主动 DROP（无害，随库保留）。
        # 2026-11-24: 外键改为表级复合 (run_id, task_id) —— 父表主键已复合，
        # 单列 REFERENCES orch_tasks(task_id) 在 foreign_keys=ON 下会报
        # "foreign key mismatch"。旧库由迁移 v21 同步重建。
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS orch_context_messages (
                context_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL REFERENCES orch_runs(run_id),
                task_id TEXT NOT NULL,
                source TEXT NOT NULL CHECK (source IN ('user', 'parent_agent', 'system')),
                message_type TEXT NOT NULL CHECK (message_type IN ('constraint', 'clarification', 'additional_context', 'correction', 'priority_update', 'reference')),
                content_redacted TEXT NOT NULL,
                apply_mode TEXT NOT NULL DEFAULT 'next_boundary' CHECK (apply_mode IN ('next_boundary', 'new_followup')),
                expected_task_revision INTEGER,
                created_at INTEGER NOT NULL,
                created_by TEXT,
                applied_at INTEGER,
                applied_step_id TEXT,
                status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'delivered', 'acknowledged', 'rejected')),
                FOREIGN KEY (run_id, task_id) REFERENCES orch_tasks(run_id, task_id)
            )
            """
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_orch_context_task_status "
            "ON orch_context_messages(task_id, status)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_orch_context_run "
            "ON orch_context_messages(run_id)"
        )
        # Phase 3 (2026-09-06): message_type / apply_mode / expected_task_revision
        # 列回填（旧库）。幂等。
        cursor.execute("PRAGMA table_info(orch_context_messages)")
        _ctx_cols = {row[1] for row in cursor.fetchall()}
        if "message_type" not in _ctx_cols:
            cursor.execute(
                "ALTER TABLE orch_context_messages "
                "ADD COLUMN message_type TEXT NOT NULL DEFAULT 'additional_context'"
            )
        if "apply_mode" not in _ctx_cols:
            cursor.execute(
                "ALTER TABLE orch_context_messages "
                "ADD COLUMN apply_mode TEXT NOT NULL DEFAULT 'next_boundary'"
            )
        if "expected_task_revision" not in _ctx_cols:
            cursor.execute(
                "ALTER TABLE orch_context_messages "
                "ADD COLUMN expected_task_revision INTEGER"
            )

        # FTS 幂等回填：把 memories_semantic 现有行同步进索引（含绕过 SemanticMemory
        # 直接写主表的行，如 evolution 晋升；重建后 force 全量重填，否则行数一致即跳过）
        backfill_semantic_fts(conn, force=fts_rebuilt)

        # N2: journal 元数据表（office_journal_specs + office_journal_generations）。
        # 通过延迟导入避免 backend.data ↔ backend.office.journal 包级循环。
        # 显式传 self：避免 ensure_journal_tables 内部 get_database() 打开全局
        # 默认库（data/sage.db），导致 xdist 多 worker 并发创建时 WAL 排他锁竞态。
        from backend.office.journal.persistence import ensure_journal_tables

        ensure_journal_tables(self)

        # Todos table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS todos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT,
                status TEXT DEFAULT 'pending',
                priority TEXT DEFAULT 'medium',
                effective_urgency TEXT,
                due_at TEXT,
                completed_at TEXT,
                project_tag TEXT,
                project_id TEXT,
                tags TEXT,
                reminder_offsets TEXT,
                reminder_fired_offsets TEXT,
                source_type TEXT,
                source_ref TEXT,
                specialist_id TEXT,
                snooze_count INTEGER DEFAULT 0,
                is_recurring INTEGER DEFAULT 0,
                recurrence_rule TEXT,
                parent_id INTEGER,
                -- 手工排序位（P1）：同层内的相对次序。REAL 步进值，相邻两项
                -- 取中点插入；间距耗尽时整层重排。新行默认 0。
                sort_order REAL DEFAULT 0,
                reminder_24h_fired INTEGER DEFAULT 0,
                reminder_1h_fired INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                -- ON DELETE SET NULL (not the default NO ACTION): projects and
                -- todo templates are hard-deleted by their owners
                -- (ProjectRepo.remove), and PRAGMA foreign_keys=ON means a
                -- plain FK would turn those deletions into IntegrityError.
                -- Todo rows survive as standalone items instead.
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE SET NULL,
                FOREIGN KEY (parent_id) REFERENCES todos(id) ON DELETE SET NULL
            )
        """)

        # Indexes
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_todos_status ON todos(status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_todos_due_at ON todos(due_at)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_todos_project_tag ON todos(project_tag)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_todos_parent_id ON todos(parent_id)")

        conn.commit()

        # Phase 1 (2026-11-17): todos.tags —— 多标签（JSON 数组字符串）。
        # Phase 1b: reminder_offsets / reminder_fired_offsets —— 自定义提醒档位
        # （分钟数组）与已触发书签。
        # Phase 2: source_type / source_ref —— 待办来源（chat 会话反向链接）。
        # Phase 3: specialist_id —— 专家专属待办；snooze_count —— 推迟次数。
        # 旧库幂等补列；新库由上方 CREATE TABLE 带上。
        cursor.execute("PRAGMA table_info(todos)")
        _todo_cols = {row[1] for row in cursor.fetchall()}
        _added = False
        for _col in (
            "tags",
            "reminder_offsets",
            "reminder_fired_offsets",
            "source_type",
            "source_ref",
            "specialist_id",
        ):
            if _col not in _todo_cols:
                cursor.execute(f"ALTER TABLE todos ADD COLUMN {_col} TEXT")
                _added = True
        if "snooze_count" not in _todo_cols:
            cursor.execute(
                "ALTER TABLE todos ADD COLUMN snooze_count INTEGER DEFAULT 0"
            )
            _added = True
        # Phase 4 (2026-11-27): sort_order —— 手工排序位（拖拽排序 / 拖拽嵌套）。
        # 旧库幂等补列；新库由上方 CREATE TABLE 带上（DEFAULT 0，与「按 id
        # 次序兜底」的历史数据兼容，无需回填）。
        if "sort_order" not in _todo_cols:
            cursor.execute("ALTER TABLE todos ADD COLUMN sort_order REAL DEFAULT 0")
            _added = True
        if _added:
            conn.commit()

        # 排序索引：必须在上面 ALTER 补列之后建 —— 旧库上 sort_order 列尚不存在时
        # CREATE INDEX 会因 no such column 直接失败。
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_todos_sort_order "
            "ON todos(parent_id, sort_order)"
        )
        conn.commit()

        # 待办全文搜索 FTS5（独立存内容表 + jieba 分词；行数不一致时幂等回填）
        ensure_todos_fts_schema(conn)
        backfill_todos_fts(conn)

        # 工作日志表 (2026-11-27, P2): 「当天做了什么」的持久化 —— 与 todos 表
        # 并列的另一条轨。todos 记「要做的事」，work_logs 记「已经做的事」。
        #
        # 双轨语义的关键在 status 列:
        #   pending   = 待确认候选（对话 LLM 抽取的产物，人工确认前不算数）
        #   confirmed = 正式记录（进日报/周报统计）
        #   dismissed = 已忽略
        # 未确认的行绝不进报告 —— 抽取误记由「确认」这一步拦住。
        #
        # 外键一律 ON DELETE SET NULL: 本库 PRAGMA foreign_keys=ON（见 434 行），
        # SQLite 默认的 NO ACTION 会让「删待办 / 删项目」直接失败。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS work_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT,
                content TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'progress',
                progress_text TEXT,
                blocker TEXT,
                todo_id INTEGER,
                project_id TEXT,
                project_tag TEXT,
                source_type TEXT NOT NULL DEFAULT 'chat',
                source_ref TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (todo_id) REFERENCES todos(id) ON DELETE SET NULL,
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE SET NULL
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_work_logs_created ON work_logs(created_at)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_work_logs_status ON work_logs(status)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_work_logs_kind ON work_logs(kind)"
        )
        conn.commit()

        # 报告存档表 (2026-11-27, P3): 日报 / 周报的落盘快照。
        # 报告是一次生成、长期留存的产物 —— 生成时刻的统计与正文都要冻结在
        # 这里，之后工作日志再改也不影响历史报告（复盘靠的是当时的结论）。
        #
        #   report_type  = daily / weekly
        #   period_start / period_end = 统计时间窗（YYYY-MM-DD，两端含）
        #   content      = Markdown 正文（LLM 生成或模板降级产物）
        #   stats_json   = 统计快照 JSON（总量 / 分类计数 / 会话数等）
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                report_type TEXT NOT NULL,
                period_start TEXT NOT NULL,
                period_end TEXT NOT NULL,
                content TEXT NOT NULL,
                stats_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_reports_created ON reports(created_at)"
        )
        conn.commit()

        # 定时任务表 (2026-10-16): 取代 scheduled_tasks.json。此前 JSON 无事务、
        # 无 WAL，文件损坏即全部任务丢失。所有时间字段为 epoch 毫秒 INTEGER，
        # schedule 为 JSON 编码 TEXT，enabled 为 0/1 INTEGER。
        # 旧数据由 ScheduledTaskRepository 的迁移入口幂等导入。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS scheduled_tasks (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                type TEXT NOT NULL CHECK(type IN ('once', 'recurring')),
                schedule TEXT NOT NULL,
                session_id TEXT NOT NULL,
                content TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at INTEGER NOT NULL,
                last_run INTEGER,
                next_run INTEGER,
                last_attempt INTEGER,
                last_status TEXT NOT NULL DEFAULT 'never',
                last_error TEXT,
                run_count INTEGER NOT NULL DEFAULT 0,
                max_runs INTEGER
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_session "
            "ON scheduled_tasks(session_id)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_next_run "
            "ON scheduled_tasks(next_run) WHERE next_run IS NOT NULL"
        )
        # ── M2 字段迁移（2026-11-06）：定时任务自动执行模式 + 执行结果字段 ──
        # 幂等：PRAGMA table_info 检查列名存在才 ALTER。与 messages/sessions 等
        # 现有迁移模式一致（参见本文件 535-590 行 messages 迁移）。
        scheduled_cols = {
            row["name"]
            for row in cursor.execute("PRAGMA table_info(scheduled_tasks)").fetchall()
        }
        if "mode" not in scheduled_cols:
            cursor.execute(
                "ALTER TABLE scheduled_tasks "
                "ADD COLUMN mode TEXT NOT NULL DEFAULT 'deliver'"
            )
        if "last_result_message_id" not in scheduled_cols:
            cursor.execute(
                "ALTER TABLE scheduled_tasks ADD COLUMN last_result_message_id TEXT"
            )
        if "last_duration_ms" not in scheduled_cols:
            cursor.execute(
                "ALTER TABLE scheduled_tasks ADD COLUMN last_duration_ms INTEGER"
            )
        # 迁移完成标记。仅凭 scheduled_tasks 是否为空来判断会导致「用户删光任务 →
        # 重启后被陈旧 JSON 备份复活」,故显式记账。每个源路径一行。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS scheduler_migrations (
                source TEXT PRIMARY KEY,
                migrated_at INTEGER NOT NULL,
                imported INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.commit()

        # ── Harness 组件注册表 (2026-10-21, plan §3.2.2 M2) ─────────────
        # Harness = 围绕 LLM 的运行时脚手架（Agent = Model + Harness）。
        # 本表登记 8 类可替换 harness 组件，并累积 effectiveness 指标，
        # 为后续的 Propose–Probe–Compose 自动优化闭环提供数据基础。
        #
        # 组件 id 采用 "<type>:<name>" 命名（如 "skill:academic-search"），
        # 与 type 列冗余但便于 prefix 查询。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS harness_components (
                id TEXT PRIMARY KEY,
                type TEXT NOT NULL CHECK(type IN (
                    'system_prompt', 'guardrails', 'memory', 'tool_guidance',
                    'subagents', 'skills', 'scripts', 'plugins'
                )),
                name TEXT NOT NULL,
                version TEXT NOT NULL DEFAULT '1.0.0',
                config_json TEXT NOT NULL DEFAULT '{}',
                usage_count INTEGER NOT NULL DEFAULT 0,
                success_count INTEGER NOT NULL DEFAULT 0,
                total_latency_ms REAL NOT NULL DEFAULT 0.0,
                user_satisfaction_sum REAL NOT NULL DEFAULT 0.0,
                user_satisfaction_count INTEGER NOT NULL DEFAULT 0,
                last_used_at INTEGER,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_harness_components_type "
            "ON harness_components(type)"
        )

        # Harness 改进提案表（阶段 3 自动优化闭环的持久化载体）。
        # proposal_json 存 Propose 阶段的候选改进；probe_result_json 存
        # Probe 阶段的对比式测试结果；evidence_json 存 Compose 阶段汇总的
        # 证据链。status 流转：pending → approved/rejected，approved 后可
        # 转 rolled_back（保留原配置快照以便回滚）。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS harness_improvements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                component_id TEXT NOT NULL,
                proposal_json TEXT NOT NULL,
                probe_result_json TEXT,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN (
                    'pending', 'approved', 'rejected', 'rolled_back'
                )),
                evidence_json TEXT,
                previous_config_json TEXT,
                created_at INTEGER NOT NULL,
                applied_at INTEGER,
                rolled_back_at INTEGER,
                FOREIGN KEY (component_id) REFERENCES harness_components(id)
                    ON DELETE CASCADE
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_harness_improvements_component "
            "ON harness_improvements(component_id, status)"
        )

        # ==================== 用户反馈系统（Phase 1: 本地会话） ====================
        # 双向会话：用户发起 + 管理员通过 Jira/GitLab/SMTP 回复，回复经转发脚本中继，
        # 客户端定期 GET 拉取。conversation_id 为客户端生成 UUID v4，全程不变。
        # 详见 docs/technical/111-feedback-relay-deployment.md §11.1
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS feedback_conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open'
                    CHECK(status IN ('open', 'resolved', 'closed')),
                tag TEXT NOT NULL DEFAULT 'other',
                remote_ticket_id TEXT,
                remote_ticket_url TEXT,
                app_version TEXT NOT NULL,
                os_info TEXT NOT NULL,
                last_activity_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS feedback_messages (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('user', 'admin')),
                body TEXT NOT NULL,
                media_ids TEXT,
                created_at INTEGER NOT NULL,
                synced_at INTEGER,
                FOREIGN KEY(conversation_id) REFERENCES feedback_conversations(id)
                    ON DELETE CASCADE
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS feedback_attachments (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                message_id TEXT,
                filename TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                FOREIGN KEY(conversation_id) REFERENCES feedback_conversations(id)
                    ON DELETE CASCADE
            )
        """)
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_fb_msg_conv "
            "ON feedback_messages(conversation_id, created_at)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_fb_conv_last "
            "ON feedback_conversations(last_activity_at DESC)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_fb_conv_remote "
            "ON feedback_conversations(remote_ticket_id)"
        )

        # ── 浏览器多账号管理 ──────────────────────────────────────
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS browser_accounts (
                id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                domain TEXT NOT NULL,
                color TEXT,
                notes TEXT,
                is_default INTEGER DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)
        cursor.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_ba_label_domain "
            "ON browser_accounts(label, domain)"
        )
        cursor.execute(
            "CREATE INDEX IF NOT EXISTS idx_ba_domain "
            "ON browser_accounts(domain)"
        )

        # ── 文档解析结果缓存（按内容哈希 + 引擎去重）────────────────
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS document_parse_cache (
              content_hash TEXT NOT NULL,
              engine TEXT NOT NULL,
              tier TEXT,
              markdown TEXT,
              structured_json TEXT,
              images_dir TEXT,
              meta_json TEXT,
              created_at INTEGER NOT NULL,
              PRIMARY KEY (content_hash, engine)
            )
            """
        )

        conn.commit()

        # C3 (DSH 对标 R9): schema 版本化迁移 —— 幂等应用所有未执行迁移。
        # 既有 DDL（CREATE IF NOT EXISTS / ALTER 防御块）保持原位，本框架
        # 服务于未来需要数据改写的迁移（纪律：只新增版本代，绝不覆写）。
        # fail-fast：迁移失败向上抛，避免带病启动（与"半应用迁移留缺口
        # 可定位"配套）。
        try:
            from backend.data.migrations.runner import run_pending_migrations

            run_pending_migrations(conn)
        except Exception:
            logger.exception("schema 迁移失败")
            raise

        # 2026-11-05: 压缩历史回填重试 —— 迁移 v13 负责首次回填；若上次
        # 有单行失败（needs_restore 仍为 1），每次启动再补一次（幂等）。
        try:
            from backend.data.session_lineage import restore_compacted_history

            restored = restore_compacted_history(conn)
            if restored:
                logger.info("启动回填压缩历史: %s 条", restored)
        except Exception as exc:  # noqa: BLE001 — 回填是增强能力
            logger.warning("启动回填压缩历史失败(忽略): %s", exc)

        logger.info("数据库初始化完成: %s", self.db_path)  # D4 (P6): 遗留 print 收敛到 logging


# 全局数据库实例
_db: Optional[Database] = None


def get_database() -> Database:
    """获取全局数据库实例"""
    global _db
    if _db is None:
        _db = Database()
    return _db
