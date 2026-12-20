# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v52：实体知识图谱 + 预写答案页（M4，对标 Hindsight entities / pages）。

- ``memory_entities`` / ``memory_entity_links``：持久化实体与
  记忆↔实体链接（替代进程内易失的 label 共现图）。
- ``memory_links``：轻量记忆间链接（temporal | semantic | causes）。
- ``memory_pages`` / ``memory_page_history``：常驻问题的预写答案页
  （由观察层合成、delta 刷新、来源观察失效时 retraction）。
全部幂等。
"""

from __future__ import annotations

from typing import Any

_ENTITY_DDL = [
    """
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
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_entity_links (
        memory_id TEXT NOT NULL,
        memory_layer TEXT NOT NULL DEFAULT 'episodic',
        entity_id TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        PRIMARY KEY (memory_id, memory_layer, entity_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_links (
        from_id TEXT NOT NULL,
        to_id TEXT NOT NULL,
        link_type TEXT NOT NULL,
        weight REAL NOT NULL DEFAULT 1.0,
        created_at INTEGER NOT NULL,
        PRIMARY KEY (from_id, to_id, link_type)
    )
    """,
]

_PAGE_DDL = [
    """
    CREATE TABLE IF NOT EXISTS memory_pages (
        id TEXT PRIMARY KEY,
        scope TEXT NOT NULL DEFAULT 'project',
        project_key TEXT,
        agent_id TEXT,
        name TEXT NOT NULL,
        question TEXT NOT NULL DEFAULT '',
        content TEXT NOT NULL DEFAULT '',
        source_observation_ids TEXT NOT NULL DEFAULT '[]',
        tags TEXT,
        structured_content TEXT,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        last_refreshed_at INTEGER,
        invalid_at INTEGER,
        UNIQUE(scope, project_key, agent_id, name)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS memory_page_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        page_id TEXT NOT NULL,
        content TEXT NOT NULL,
        replaced_at INTEGER NOT NULL
    )
    """,
]

_INDEX_DDL = [
    "CREATE INDEX IF NOT EXISTS idx_entity_links_entity "
    "ON memory_entity_links(entity_id)",
    "CREATE INDEX IF NOT EXISTS idx_entity_links_memory "
    "ON memory_entity_links(memory_id)",
    "CREATE INDEX IF NOT EXISTS idx_pages_project "
    "ON memory_pages(scope, project_key)",
    "CREATE INDEX IF NOT EXISTS idx_page_history_page "
    "ON memory_page_history(page_id, replaced_at DESC)",
]


def _v52_memory_entities_pages(conn: Any) -> None:
    cursor = conn.cursor()
    for ddl in _ENTITY_DDL + _PAGE_DDL + _INDEX_DDL:
        cursor.execute(ddl)
    conn.commit()
