"""v29 — 事实账本 / 侦察缓存 / 计划修订历史三表。

对应 2026-12-03 智能体能力优化方案 M1。三张表一次加齐，避免多版本
迁移碎片化。

表 1 — ``orch_facts``：事实账本（对齐 Hermes FactLedger 语义）
- fact_id: TEXT PK — UUID v4
- scope: TEXT NOT NULL — 作用域（会话 ID / 项目 ID / "global"）
- subject: TEXT NOT NULL — 事实主体
- predicate: TEXT NOT NULL — 谓词
- value: TEXT NOT NULL — 事实值
- source: TEXT / NULL — 来源（URL / 文件路径 / 工具名）
- confidence: REAL — 置信度 0.0–1.0
- status: TEXT — active / superseded / contested / retracted
- valid_from: INTEGER NOT NULL — 生效时间（Unix 毫秒）
- valid_to: INTEGER / NULL — 失效时间（Unix 毫秒），NULL 表示仍有效
- superseded_by: TEXT / NULL — 被哪条事实取代
- created_at: INTEGER NOT NULL — 入账时间（Unix 毫秒）
- UNIQUE(scope, subject, predicate, valid_from)

表 2 — ``orch_scout_cache``：侦察结果缓存
- cache_key: TEXT PK — sha256(goal 归一化 + 相关文件哈希)
- scope: TEXT NOT NULL — 作用域
- goal: TEXT NOT NULL — 原始侦察目标
- payload_json: TEXT NOT NULL — 缓存的侦察结果 JSON
- created_at: INTEGER NOT NULL — 写入时间（Unix 毫秒）
- expires_at: INTEGER NOT NULL — 过期时间（Unix 毫秒）

表 3 — ``orch_plan_revisions``：计划修订历史
- revision_id: TEXT PK — UUID v4
- run_id: TEXT NOT NULL — 所属 run
- revision: INTEGER NOT NULL — 修订序号（自增）
- plan_json: TEXT NOT NULL — 该版本的计划 JSON
- reason: TEXT / NULL — 修订原因
- created_at: INTEGER NOT NULL — 修订时间（Unix 毫秒）
- UNIQUE(run_id, revision)
"""

from __future__ import annotations

from typing import Any


def _v29_fact_ledger(conn: Any) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS orch_facts (
            fact_id TEXT PRIMARY KEY,
            scope TEXT NOT NULL,
            subject TEXT NOT NULL,
            predicate TEXT NOT NULL,
            value TEXT NOT NULL,
            source TEXT,
            confidence REAL NOT NULL DEFAULT 1.0,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK(status IN ('active','superseded','contested','retracted')),
            valid_from INTEGER NOT NULL,
            valid_to INTEGER,
            superseded_by TEXT,
            created_at INTEGER NOT NULL,
            UNIQUE(scope, subject, predicate, valid_from)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_orch_facts_scope ON orch_facts(scope)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_orch_facts_lookup "
        "ON orch_facts(scope, subject, predicate)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_orch_facts_status "
        "ON orch_facts(scope, status)"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS orch_scout_cache (
            cache_key TEXT PRIMARY KEY,
            scope TEXT NOT NULL,
            goal TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_orch_scout_cache_expiry "
        "ON orch_scout_cache(expires_at)"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS orch_plan_revisions (
            revision_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            plan_json TEXT NOT NULL,
            reason TEXT,
            created_at INTEGER NOT NULL,
            UNIQUE(run_id, revision)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_orch_plan_revisions_run "
        "ON orch_plan_revisions(run_id, revision)"
    )
