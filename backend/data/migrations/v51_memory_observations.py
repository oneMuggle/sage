# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v51：观察层（evidence-grounded observations）+ 事实视角列（M3，对标 Hindsight）。

- ``memories_observations``：去重后的信念（content）+ 证据
  （source_memory_ids / source_quotes / proof_count）+ 新鲜度
  （last_evidence_at > updated_at 即 stale）+ 软失效（invalid_at）。
- ``observation_history``：每次 refine 前的旧文本快照（演进史，上限 50 条/条）。
- ``memories_observations_fts``：观察层 FTS5（jieba 分词文本由 Python 侧同步）。
- ``memories_episodic`` / ``memories_semantic`` 补 ``perspective`` 列
  （world | experience，按说话人判定）。
全部幂等。
"""

from __future__ import annotations

import contextlib
from typing import Any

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


def _add_column(cursor: Any, table: str, column: str, ddl: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    columns = {row["name"] for row in cursor.fetchall()}
    if columns and column not in columns:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _v51_memory_observations(conn: Any) -> None:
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
    with contextlib.suppress(Exception):
        cursor.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS memories_observations_fts "
            "USING fts5(content, title, tags)"
        )
    for table in ("memories_episodic", "memories_semantic"):
        _add_column(cursor, table, "perspective", "perspective TEXT")
    conn.commit()
