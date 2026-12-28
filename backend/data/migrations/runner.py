# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""schema 版本化迁移框架（DSH 对标 R9，C3）。

对标 deepseek-harness 的会话格式"代"纪律：**迁移只新增版本命名的后继，
绝不移动 / 覆写 / 删除已提交代**。

现状：`database.py` 的 schema 演进全靠 `CREATE TABLE IF NOT EXISTS` +
散落的 `ALTER ... IF NOT IN columns` 防御块，没有版本号——无法回答
"这个库跑的是哪一版 schema"，也无法表达"需要数据改写"的迁移（加列
防御块覆盖不了的场景）。本框架提供：

- `schema_version` 表（版本号 → 已应用迁移的账本）；
- `MIGRATIONS`：有序迁移注册表（版本号 → 迁移函数）；
- :func:`run_pending_migrations`：幂等应用所有未执行迁移（已应用版本
  直接跳过）。`init_db` 末尾调用一次。

SE1 的 `session_events` 表等既有 DDL 保持原位（它们是幂等 DDL，等价于
基线 schema 的一部分）；本框架服务于**未来**的迁移（需要数据改写、
无法用 IF NOT EXISTS 表达的变更）。

迁移函数约定：
- 签名 ``(conn) -> None``（sqlite3.Connection，调用方控制事务/提交——
  迁移函数内自行 commit，失败自行回滚并抛异常，框架不吞错）；
- 一旦合入，版本号与函数体**只修 bug 不改语义**（对齐 dsh 纪律）；
- 新迁移追加在 `MIGRATIONS` 末尾，版本号严格递增。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, List, Tuple

from backend.data.migrations.v17_office_rules import _v17_office_rules
from backend.data.migrations.v19_browser_actions import _v19_browser_actions
from backend.data.migrations.v20_usage_run_id import _v20_usage_events_run_id
from backend.data.migrations.v21_orch_tasks_composite_pk import (
    _v21_orch_tasks_composite_pk,
)
from backend.data.migrations.v22_rule_extraction_metadata import (
    _v22_rule_extraction_metadata,
)
from backend.data.migrations.v23_presentation_templates import (
    _v23_presentation_templates,
)
from backend.data.migrations.v24_task_claim_columns_and_outbox import (
    _v24_task_claim_columns_and_outbox,
)
from backend.data.migrations.v25_session_target import _v25_session_target
from backend.data.migrations.v26_task_run_ledger import _v26_task_run_ledger
from backend.data.migrations.v27_off_peak_tasks import _v27_off_peak_tasks
from backend.data.migrations.v28_compaction_events import _v28_compaction_events
from backend.data.migrations.v29_fact_ledger import _v29_fact_ledger
from backend.data.migrations.v30_task_system_correctness import (
    _v30_task_system_correctness,
)
from backend.data.migrations.v31_scheduled_occurrences import (
    _v31_scheduled_occurrences,
)
from backend.data.migrations.v32_lane_run_id import _v32_lane_run_id
from backend.data.migrations.v33_off_peak_priority import _v33_off_peak_priority
from backend.data.migrations.v34_compaction_telemetry import (
    _v34_compaction_telemetry,
)
from backend.data.migrations.v35_service_leases import _v35_service_leases
from backend.data.migrations.v36_task_system_reliability import (
    _v36_task_system_reliability,
)
from backend.data.migrations.v37_goal_verifier_plan_revisions import (
    _v37_goal_verifier_plan_revisions,
)
from backend.data.migrations.v38_capacity_groups import _v38_capacity_groups
from backend.data.migrations.v39_goal_wait_quality_gates import (
    _v39_goal_wait_quality_gates,
)
from backend.data.migrations.v40_notification_outbox_history import (
    _v40_notification_outbox_history,
)
from backend.data.migrations.v41_scheduled_task_timezone import (
    _v41_scheduled_task_timezone,
)
from backend.data.migrations.v42_off_peak_dedupe_failure_kind import (
    _v42_off_peak_dedupe_failure_kind,
)
from backend.data.migrations.v43_agent_deliveries import (
    _v43_agent_deliveries,
)
from backend.data.migrations.v44_background_jobs_process_identity import (
    _v44_background_jobs_process_identity,
)
from backend.data.migrations.v45_goal_runtime_identity import (
    _v45_goal_runtime_identity,
)
from backend.data.migrations.v46_wiki_research_jobs import (
    _v46_wiki_research_jobs,
)
from backend.data.migrations.v47_orch_task_board_claims import (
    _v47_orch_task_board_claims,
)
from backend.data.migrations.v48_goal_conditional_condition_backfill import (
    _v48_goal_conditional_condition_backfill,
)
from backend.data.migrations.v49_project_profile_soft_invalidation import (
    _v49_project_profile_soft_invalidation,
)
from backend.data.migrations.v50_memory_occurred_at import (
    _v50_memory_occurred_at,
)
from backend.data.migrations.v51_memory_observations import (
    _v51_memory_observations,
)
from backend.data.migrations.v52_memory_entities_pages import (
    _v52_memory_entities_pages,
)
from backend.data.migrations.v53_writing_draft_versions import (
    _v53_writing_draft_versions,
)
from backend.data.migrations.v54_hive_rooms import _v54_hive_rooms
from backend.data.migrations.v55_hive_seat_cursors import (
    _v55_hive_seat_cursors,
)
from backend.data.migrations.v56_goal_lifecycle import _v56_goal_lifecycle

logger = logging.getLogger(__name__)

#: 迁移注册表：(版本号, 名称, 迁移函数)。**只追加，不改历史条目。**
MIGRATIONS: List[Tuple[int, str, Callable[[Any], None]]] = []


def register_migration(version: int, name: str, fn: Callable[[Any], None]) -> None:
    """注册一个迁移（供本包内模块与测试使用；版本号必须严格递增）。"""
    if MIGRATIONS and version <= MIGRATIONS[-1][0]:
        raise ValueError(f"迁移版本号必须严格递增: {version} <= {MIGRATIONS[-1][0]}")
    MIGRATIONS.append((version, name, fn))


def _v1_schema_baseline(conn: Any) -> None:
    """v1 基线迁移：no-op（当前 DDL 状态由 init_db 幂等 DDL 保证）。"""


register_migration(1, "schema_baseline", _v1_schema_baseline)


def _v2_messages_columns(conn: Any) -> None:
    """v2：messages 表补齐 reasoning_content/step_index/segment_id/subtype 列。

    收编自 init_db 中散落的 ALTER 防御块（C3b v2）。幂等：PRAGMA 检查
    列存在性，已存在则跳过。
    """
    cursor = conn.cursor()
    cursor.execute("PRAGMA table_info(messages)")
    columns = {row["name"] for row in cursor.fetchall()}
    if "reasoning_content" not in columns:
        cursor.execute("ALTER TABLE messages ADD COLUMN reasoning_content TEXT")
        conn.commit()
    if "step_index" not in columns:
        cursor.execute("ALTER TABLE messages ADD COLUMN step_index INTEGER")
        conn.commit()
    if "segment_id" not in columns:
        cursor.execute("ALTER TABLE messages ADD COLUMN segment_id INTEGER DEFAULT 0")
        conn.commit()
    if "subtype" not in columns:
        cursor.execute("ALTER TABLE messages ADD COLUMN subtype TEXT")
        conn.commit()


register_migration(2, "messages_columns", _v2_messages_columns)


def _v3_sessions_columns(conn: Any) -> None:
    """v3：sessions 表补齐 fork_root/forked_at_message_id/run_status/last_error/last_run_at 列。

    收编自 init_db 中散落的 ALTER 防御块（C3b v3）。幂等：PRAGMA 检查
    列存在性，已存在则跳过。
    """
    cursor = conn.cursor()
    cursor.execute("PRAGMA table_info(sessions)")
    columns = {row["name"] for row in cursor.fetchall()}
    if "fork_root" not in columns:
        cursor.execute("ALTER TABLE sessions ADD COLUMN fork_root TEXT")
        conn.commit()
    if "forked_at_message_id" not in columns:
        cursor.execute("ALTER TABLE sessions ADD COLUMN forked_at_message_id TEXT")
        conn.commit()
    if "run_status" not in columns:
        cursor.execute("ALTER TABLE sessions ADD COLUMN run_status TEXT DEFAULT 'idle'")
        conn.commit()
    if "last_error" not in columns:
        cursor.execute("ALTER TABLE sessions ADD COLUMN last_error TEXT")
        conn.commit()
    if "last_run_at" not in columns:
        cursor.execute("ALTER TABLE sessions ADD COLUMN last_run_at INTEGER")
        conn.commit()


register_migration(3, "sessions_columns", _v3_sessions_columns)


def _v4_memories_episodic_columns(conn: Any) -> None:
    """v4：memories_episodic 表补齐 scope/project_key/invalid_at/supersedes_id 列。

    收编自 init_db 中散落的 ALTER 防御块（C3b v4）。幂等：PRAGMA 检查
    列存在性，已存在则跳过。scope 默认 'user'（P1 作用域轴，存量行跨
    项目可见，与旧行为一致）；invalid_at/supersedes_id 为 P3 时间有效区。
    """
    cursor = conn.cursor()
    cursor.execute("PRAGMA table_info(memories_episodic)")
    columns = {row["name"] for row in cursor.fetchall()}
    if "scope" not in columns:
        cursor.execute("ALTER TABLE memories_episodic ADD COLUMN scope TEXT DEFAULT 'user'")
        conn.commit()
    if "project_key" not in columns:
        cursor.execute("ALTER TABLE memories_episodic ADD COLUMN project_key TEXT")
        conn.commit()
    if "invalid_at" not in columns:
        cursor.execute("ALTER TABLE memories_episodic ADD COLUMN invalid_at INTEGER")
        conn.commit()
    if "supersedes_id" not in columns:
        cursor.execute("ALTER TABLE memories_episodic ADD COLUMN supersedes_id TEXT")
        conn.commit()


register_migration(4, "memories_episodic_columns", _v4_memories_episodic_columns)


def _v5_artifacts_office_columns(conn: Any) -> None:
    """v5：artifacts 表补齐 workspace_path 与 format_spec 列（F1 产物直通交付抽屉）。"""
    cursor = conn.cursor()
    cursor.execute("PRAGMA table_info(artifacts)")
    columns = {row["name"] for row in cursor.fetchall()}
    if "workspace_path" not in columns:
        cursor.execute("ALTER TABLE artifacts ADD COLUMN workspace_path TEXT")
        conn.commit()
    if "format_spec" not in columns:
        cursor.execute("ALTER TABLE artifacts ADD COLUMN format_spec TEXT")
        conn.commit()


register_migration(5, "artifacts_office_columns", _v5_artifacts_office_columns)


def _v6_project_milestones_hierarchy(conn: Any) -> None:
    """v6：project_milestones 表新增 parent_id / estimated_days 列。

    支撑 AI 任务分解（M1）：里程碑可嵌套为树形结构，子里程碑指向父节点；
    estimated_days 记录 AI 估算工时，供项目进度顾问（M3）使用。
    幂等：PRAGMA 检查列存在性，已存在则跳过。
    """
    cursor = conn.cursor()
    cursor.execute("PRAGMA table_info(project_milestones)")
    columns = {row["name"] for row in cursor.fetchall()}
    if "parent_id" not in columns:
        cursor.execute("ALTER TABLE project_milestones ADD COLUMN parent_id TEXT")
        conn.commit()
    if "estimated_days" not in columns:
        cursor.execute("ALTER TABLE project_milestones ADD COLUMN estimated_days REAL")
        conn.commit()
    # parent_id 索引（get_tree 查询子节点用）
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_milestones_parent" " ON project_milestones(parent_id)"
    )
    conn.commit()


register_migration(6, "project_milestones_hierarchy", _v6_project_milestones_hierarchy)


def _v7_material_semantic_index_marker(conn: Any) -> None:
    """v7：M4 语义索引管线激活标记。

    向量表 ``project_materials_vec_{dims}`` 由 ProjectMaterialIndexer
    在首次索引时按需创建（sqlite-vec virtual table），不在此处硬编码。
    此迁移仅标记 schema 版本已升级到 M4，同时删除 P0 backfill 的残留
    （P0 backfill 此前在 database.py init_db 中把 pending_index 全量回填
    为 ready，M4 接入后不再需要）。
    """
    # No-op: 向量表由 indexer 动态创建
    # P0 backfill 删除在 database.py 中同步执行


register_migration(7, "material_semantic_index", _v7_material_semantic_index_marker)


def _v8_add_design_tables(conn: Any) -> None:
    """v8：创建设计工作室的 design_projects 与 design_artifacts 表。

    design_projects 存储设计项目元数据（名称、类型、系统/模板 ID、简报、
    状态机）；design_artifacts 存储每个项目产出的产物（版本化文件路径、
    导出格式、来源 prompt）。外键 CASCADE 删除，索引覆盖常用查询路径。
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS design_projects (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('prototype', 'deck')),
            system_id TEXT NOT NULL,
            template_id TEXT NOT NULL,
            brief TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK(status IN ('draft', 'generating', 'complete', 'error')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS design_artifacts (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL
                REFERENCES design_projects(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            file_path TEXT NOT NULL,
            kind TEXT NOT NULL
                CHECK(kind IN ('html', 'deck', 'standalone')),
            title TEXT NOT NULL,
            export_formats TEXT NOT NULL DEFAULT '[]',
            source_prompt TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(project_id, version)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_design_artifacts_project " "ON design_artifacts(project_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_design_projects_status " "ON design_projects(status)"
    )


register_migration(8, "add_design_tables", _v8_add_design_tables)


def _v9_add_autonomous_goals_tables(conn: Any) -> None:
    """v9：新增自主目标执行系统表。

    新增三张表：
    - autonomous_goals：用户定义的自主目标
    - goal_execution_rounds：执行轮次记录
    - time_window_presets：时间窗口预设配置

    所有表均使用 CREATE TABLE IF NOT EXISTS 确保幂等。
    """
    # 自主目标表
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS autonomous_goals (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            session_id TEXT,
            time_window TEXT NOT NULL,
            budget TEXT NOT NULL,
            checkpoints TEXT DEFAULT '[]',
            rounds TEXT DEFAULT '[]',
            current_round INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT,
            total_tokens_used INTEGER DEFAULT 0,
            completion_percentage REAL DEFAULT 0.0,
            degradation_level TEXT DEFAULT 'none',
            last_error TEXT
        )
        """
    )

    # 执行轮次表
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS goal_execution_rounds (
            id TEXT PRIMARY KEY,
            goal_id TEXT NOT NULL,
            round_number INTEGER NOT NULL,
            started_at TEXT NOT NULL,
            completed_at TEXT,
            tasks_executed INTEGER DEFAULT 0,
            tasks_succeeded INTEGER DEFAULT 0,
            tasks_failed INTEGER DEFAULT 0,
            tokens_used INTEGER DEFAULT 0,
            checkpoints_verified INTEGER DEFAULT 0,
            degradation_level TEXT DEFAULT 'none',
            error_message TEXT,
            llm_review TEXT,
            FOREIGN KEY (goal_id) REFERENCES autonomous_goals(id) ON DELETE CASCADE
        )
        """
    )

    # 时间窗口预设表
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS time_window_presets (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            config TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )

    # 创建索引
    conn.execute("CREATE INDEX IF NOT EXISTS idx_goals_status ON autonomous_goals(status)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_goals_created_at ON autonomous_goals(created_at DESC)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rounds_goal_id ON goal_execution_rounds(goal_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_rounds_started_at ON goal_execution_rounds(started_at DESC)"
    )

    conn.commit()


register_migration(9, "add_autonomous_goals_tables", _v9_add_autonomous_goals_tables)


def _v10_feedback_conversations_tag(conn: Any) -> None:
    """v10：feedback_conversations 表新增 tag 列（bug / feature / other）。

    会话标签供用户自行归类反馈，客户端据此在列表里显示徽标并做筛选。
    老库里的历史会话一律落到 ``'other'``，不改变既有行为。
    幂等：PRAGMA 检查列存在性，已存在则跳过。
    """
    cursor = conn.cursor()
    cursor.execute("PRAGMA table_info(feedback_conversations)")
    columns = {row["name"] for row in cursor.fetchall()}
    if columns and "tag" not in columns:
        cursor.execute(
            "ALTER TABLE feedback_conversations ADD COLUMN tag TEXT NOT NULL DEFAULT 'other'"
        )
        conn.commit()


register_migration(10, "feedback_conversations_tag", _v10_feedback_conversations_tag)


def _v11_compacted_history_retention(conn: Any) -> None:
    """v11：非破坏性压缩 —— ``messages.compacted_at`` + 存量压缩历史回填。

    main 分支版本号说明：release/win7 上同功能注册为 v13（v11/v12 已被
    specialist 记忆隔离/版本快照迁移占用）；两分支各自维护连续版本序列。

    1. ``messages`` 补 ``compacted_at``（展示历史标记，不进入 LLM 上下文）；
    2. ``session_lineage`` 补 ``needs_restore``（旧式破坏性压缩的归档待回填；
       新式非破坏压缩创建的归档写 0，跳过回填）；
    3. 把旧式归档前缀复制回父会话（仅展示），幂等 —— 回填完成后置 0。

    幂等容错：``messages`` 或 ``session_lineage`` 不存在时（单元测试 fixture
    仅建部分表）静默跳过，交由后续 init_db 建表兜底。
    """
    cursor = conn.cursor()

    existing_tables = {
        row[0]
        for row in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "messages" in existing_tables:
        cursor.execute("PRAGMA table_info(messages)")
        columns = {row[1] for row in cursor.fetchall()}
        if "compacted_at" not in columns:
            cursor.execute("ALTER TABLE messages ADD COLUMN compacted_at INTEGER")
            conn.commit()

    from backend.data.session_lineage import (
        ensure_lineage_schema,
        restore_compacted_history,
    )

    # ensure_lineage_schema 会建 session_lineage；fixture 未建 sessions 时
    # 回填 SQL 的 JOIN 会失败，交由 restore 内部 try/except 兜底（不抛）。
    ensure_lineage_schema(conn)
    conn.commit()
    lineage_cols = {row[1] for row in conn.execute("PRAGMA table_info(session_lineage)").fetchall()}
    if "needs_restore" not in lineage_cols:
        # fail-fast：列没补上就不能吞掉回填（否则 v11 会被记账为已应用）
        raise RuntimeError("session_lineage.needs_restore 迁移失败")
    restore_compacted_history(conn)


register_migration(11, "compacted_history_retention", _v11_compacted_history_retention)


def _v12_memory_agent_columns(conn: Any) -> None:
    """v12：记忆表增加 agent_id 维度（M3 专家私有记忆隔离）。

    ``agent_id IS NULL`` = 共享层（存量行不回填，保持既有可见性）；
    非空 = 该专家私有。复合索引支撑「私有 ∪ 共享」过滤
    ``(agent_id = ? OR agent_id IS NULL)`` 与作用域组合查询。
    幂等：PRAGMA 检查列存在性，已存在则跳过。
    """
    for table, index_name in (
        ("memories_episodic", "idx_episodic_agent"),
        ("memories_semantic", "idx_semantic_agent"),
    ):
        cursor = conn.cursor()
        cursor.execute(f"PRAGMA table_info({table})")
        columns = {row[1] for row in cursor.fetchall()}
        if not columns:
            # 表不存在（极老库尚未建表）——交由 init_db DDL 负责，跳过。
            continue
        if "agent_id" not in columns:
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN agent_id TEXT")
            conn.commit()
        cursor.execute(
            f"CREATE INDEX IF NOT EXISTS {index_name} " f"ON {table}(agent_id, scope, project_key)"
        )
    conn.commit()


register_migration(12, "memory_agent_columns", _v12_memory_agent_columns)


def _v13_agent_version_and_eval_tables(conn: Any) -> None:
    """M4-T3：专家人设快照表 + 评测记录表。

    - ``agent_versions``：完整 profile JSON 快照，主键 ``(agent_id, version)``。
      配合 ``legacy_agent_routes`` 的创建/更新/回滚钩子，提供 diff 与回滚能力。
    - ``agent_eval_runs``：黄金任务集评测结果（M4-T4），按 run_id 主键。

    两张表均用 ``CREATE TABLE IF NOT EXISTS``，幂等；新库与老库行为一致。
    """
    conn.execute(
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
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_versions_agent "
        "ON agent_versions(agent_id, version DESC)"
    )
    conn.execute(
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
    conn.commit()


register_migration(13, "agent_version_and_eval_tables", _v13_agent_version_and_eval_tables)


def _v14_agents_last_used_at(conn: Any) -> None:
    """v14：agents 增加最近使用时间（P2-b 专家卡片「N 天前使用」）。

    毫秒 Unix 时间戳，与 sessions.updated_at 同口径；存量行保持 NULL
    （视为从未使用）。由聊天路径在专家会话成功响应后 best-effort 更新。
    """
    cursor = conn.cursor()
    cursor.execute("PRAGMA table_info(agents)")
    columns = {row[1] for row in cursor.fetchall()}
    if not columns:
        # 极老库尚未建 agents 表 —— 交由 init_db DDL 负责，跳过。
        return
    if "last_used_at" not in columns:
        cursor.execute("ALTER TABLE agents ADD COLUMN last_used_at INTEGER")
        conn.commit()


register_migration(14, "agents_last_used_at", _v14_agents_last_used_at)


def _v15_agents_sort_order(conn: Any) -> None:
    """v15：agents 增加手动排序位（P2-d 置顶 / 排序）。

    存量回填：按 ``updated_at`` 倒序（最近更新的排在前面），与原有
    ``ORDER BY id`` 的观感接近。置顶 = 取更小的 sort_order。
    """
    cursor = conn.cursor()
    cursor.execute("PRAGMA table_info(agents)")
    columns = {row[1] for row in cursor.fetchall()}
    if not columns:
        # 极老库尚未建 agents 表 —— 交由 init_db DDL 负责，跳过。
        return
    if "sort_order" not in columns:
        cursor.execute("ALTER TABLE agents ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")
        conn.commit()
        cursor.execute(
            """
            UPDATE agents SET sort_order = (
                SELECT COUNT(*) FROM agents AS a2 WHERE a2.updated_at > agents.updated_at
            )
            """
        )
        conn.commit()


register_migration(15, "agents_sort_order", _v15_agents_sort_order)


def _v16_group_chat_support(conn: Any) -> None:
    """v16：群聊支持（M2 私聊/群聊）。

    - ``sessions.conversation_type``：``'dm'``（默认）| ``'group'``；
    - ``conversation_participants``：群聊参与者（含 host/member 与发言顺序）；
    - ``messages.sender_agent_id``：assistant 行的实际发言专家（NULL = 用户/未标注）。
    """
    cursor = conn.cursor()
    cursor.execute("PRAGMA table_info(sessions)")
    session_cols = {row[1] for row in cursor.fetchall()}
    if session_cols and "conversation_type" not in session_cols:
        cursor.execute("ALTER TABLE sessions ADD COLUMN conversation_type TEXT DEFAULT 'dm'")
        conn.commit()

    cursor.execute("PRAGMA table_info(messages)")
    message_cols = {row[1] for row in cursor.fetchall()}
    if message_cols and "sender_agent_id" not in message_cols:
        cursor.execute("ALTER TABLE messages ADD COLUMN sender_agent_id TEXT")
        conn.commit()

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS conversation_participants (
            conversation_id TEXT NOT NULL,
            agent_id        TEXT NOT NULL,
            role            TEXT NOT NULL DEFAULT 'member',
            speak_order     INTEGER NOT NULL DEFAULT 0,
            enabled         INTEGER NOT NULL DEFAULT 1,
            added_at        INTEGER NOT NULL,
            PRIMARY KEY (conversation_id, agent_id)
        )
        """
    )
    conn.commit()


register_migration(16, "group_chat_support", _v16_group_chat_support)
register_migration(17, "office_rules", _v17_office_rules)


def _v18_normalize_millisecond_timestamps(conn: Any) -> None:
    """v18：把记忆/会话相关表的历史秒级时间戳归一为毫秒。

    背景：仓储层当前统一写毫秒，但历史上部分行落的是秒（质量评分器
    一直用 ``_as_millis`` 兼容）。进化任务的 30 天/7 天阈值按毫秒比较，
    若遗留秒级行被当作毫秒，会被误判为“极旧记忆”而提前修剪/衰减。
    本迁移只转换 ``0 < col < 1e11`` 的值（秒级 epoch），幂等可重跑。
    ``evolution_log.created_at`` 按设计是秒（前端契约），不在转换范围。
    """
    second_like_limit = 100_000_000_000
    targets = (
        ("sessions", ("created_at", "updated_at", "last_message_at", "last_run_at")),
        ("messages", ("created_at", "compacted_at")),
        (
            "memories_episodic",
            ("created_at", "accessed_at", "expires_at", "invalid_at"),
        ),
        ("memories_semantic", ("created_at", "invalid_at")),
        ("memories_evolution_log", ("created_at",)),
    )
    for table, columns in targets:
        cursor = conn.execute(f"PRAGMA table_info({table})")
        existing = {row["name"] for row in cursor.fetchall()}
        for column in columns:
            if column not in existing:
                continue
            conn.execute(
                f"UPDATE {table} SET {column} = {column} * 1000 "
                f"WHERE {column} > 0 AND {column} < ?",
                (second_like_limit,),
            )
    conn.commit()


register_migration(
    18, "normalize_millisecond_timestamps", _v18_normalize_millisecond_timestamps
)

register_migration(19, "browser_actions", _v19_browser_actions)
register_migration(20, "usage_events_run_id", _v20_usage_events_run_id)
register_migration(21, "orch_tasks_composite_pk", _v21_orch_tasks_composite_pk)
register_migration(22, "rule_extraction_metadata", _v22_rule_extraction_metadata)
register_migration(23, "presentation_templates", _v23_presentation_templates)
register_migration(
    24, "task_claim_columns_and_outbox", _v24_task_claim_columns_and_outbox
)
register_migration(25, "session_target", _v25_session_target)
register_migration(26, "task_run_ledger", _v26_task_run_ledger)
register_migration(27, "off_peak_tasks", _v27_off_peak_tasks)
register_migration(28, "compaction_events", _v28_compaction_events)
register_migration(29, "fact_ledger", _v29_fact_ledger)
register_migration(
    30, "task_system_correctness", _v30_task_system_correctness
)
register_migration(
    31, "scheduled_occurrences", _v31_scheduled_occurrences
)
register_migration(32, "lane_run_id", _v32_lane_run_id)
register_migration(33, "off_peak_priority", _v33_off_peak_priority)
register_migration(34, "compaction_telemetry", _v34_compaction_telemetry)
register_migration(35, "service_leases", _v35_service_leases)
register_migration(
    36, "task_system_reliability", _v36_task_system_reliability
)
register_migration(
    37,
    "goal_verifier_plan_revisions",
    _v37_goal_verifier_plan_revisions,
)
register_migration(38, "capacity_groups", _v38_capacity_groups)
register_migration(
    39, "goal_wait_quality_gates", _v39_goal_wait_quality_gates
)
register_migration(
    40, "notification_outbox_history", _v40_notification_outbox_history
)
register_migration(
    41, "scheduled_task_timezone", _v41_scheduled_task_timezone
)
register_migration(
    42,
    "off_peak_dedupe_failure_kind",
    _v42_off_peak_dedupe_failure_kind,
)
register_migration(
    43, "agent_deliveries", _v43_agent_deliveries
)
register_migration(
    44,
    "background_jobs_process_identity",
    _v44_background_jobs_process_identity,
)
register_migration(
    45, "goal_runtime_identity", _v45_goal_runtime_identity
)
register_migration(
    46, "wiki_research_jobs", _v46_wiki_research_jobs
)
register_migration(
    47, "orch_task_board_claims", _v47_orch_task_board_claims
)
register_migration(
    48,
    "goal_conditional_condition_backfill",
    _v48_goal_conditional_condition_backfill,
)
register_migration(
    49,
    "project_profile_soft_invalidation",
    _v49_project_profile_soft_invalidation,
)
register_migration(
    50,
    "memory_occurred_at",
    _v50_memory_occurred_at,
)
register_migration(
    51,
    "memory_observations",
    _v51_memory_observations,
)
register_migration(
    52,
    "memory_entities_pages",
    _v52_memory_entities_pages,
)
register_migration(
    53,
    "writing_draft_versions",
    _v53_writing_draft_versions,
)
register_migration(54, "hive_rooms", _v54_hive_rooms)
register_migration(55, "hive_seat_cursors", _v55_hive_seat_cursors)
register_migration(56, "goal_lifecycle", _v56_goal_lifecycle)


def ensure_version_table(conn: Any) -> None:
    """建 `schema_version` 账本表（幂等）。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at INTEGER NOT NULL
        )
        """
    )
    conn.commit()


def applied_versions(conn: Any) -> set:
    """已应用的版本号集合。"""
    cursor = conn.execute("SELECT version FROM schema_version")
    return {int(row[0]) for row in cursor.fetchall()}


def run_pending_migrations(conn: Any) -> List[int]:
    """按序应用所有未执行迁移，返回本次实际应用的版本号列表（升序）。

    单个迁移失败：异常向上抛（由调用方决定降级——init_db 语境下
    fail-fast 比带病启动安全，与"绝不覆写已提交代"的纪律配套：
    半应用的迁移留下 schema_version 缺口即可定位）。
    """
    import time

    ensure_version_table(conn)
    done = applied_versions(conn)
    applied_now: List[int] = []
    for version, name, fn in MIGRATIONS:
        if version in done:
            continue
        logger.info("应用 schema 迁移 v%s: %s", version, name)
        fn(conn)
        conn.execute(
            "INSERT INTO schema_version (version, name, applied_at) VALUES (?, ?, ?)",
            (version, name, int(time.time())),
        )
        conn.commit()
        applied_now.append(version)
    if applied_now:
        logger.info("schema 迁移完成: %s", applied_now)
    return applied_now


__all__ = [
    "MIGRATIONS",
    "applied_versions",
    "ensure_version_table",
    "register_migration",
    "run_pending_migrations",
]
