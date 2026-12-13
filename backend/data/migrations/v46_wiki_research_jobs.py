# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v46：深调研任务持久化（P2-5）。

对标 opencode durable execution claim：``wiki_research_jobs`` 记录每次
深调研（wiki ``/deep-research`` 与编排 scout_deep）的任务状态与阶段
检查点，支撑「单飞认领（claim_running + lease）+ resume_attempts 预算 +
断点续跑」：

- ``checkpoint_json``：ResearchTask 的阶段产物快照（queries /
  web_results / synthesis / saved_path），每阶段完成后写入；
- ``resume_attempts``：每次认领 +1，超过上限不再续跑（防毒任务）；
- ``claim_running`` / ``lease_expires_at``：SQL 级独占认领，崩溃遗留的
  running 任务 lease 过期后可被接管（接管时标记 interrupted）。

幂等：``CREATE TABLE IF NOT EXISTS`` + ``CREATE INDEX IF NOT EXISTS``。
"""

from __future__ import annotations

from typing import Any


def _v46_wiki_research_jobs(conn: Any) -> None:
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS wiki_research_jobs (
            job_id TEXT PRIMARY KEY,
            topic TEXT NOT NULL,
            project_root TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            checkpoint_json TEXT,
            resume_attempts INTEGER NOT NULL DEFAULT 0,
            claim_running INTEGER NOT NULL DEFAULT 0,
            claimed_at TEXT,
            lease_expires_at TEXT,
            error_json TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )
        """
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_wiki_research_jobs_lookup "
        "ON wiki_research_jobs(topic, project_root, status)"
    )
    conn.commit()
