# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v53：写作草稿多版本留痕（P2-5，对标 patent-disclosure 时间戳版本纪律）。

- ``writing_draft_versions``：``update_session`` 草稿变更时自动快照
  （每会话 version 递增 1；char_count 便于列表展示不拉大字段）；
- 索引 ``idx_writing_draft_versions_session`` 按 (session_id, version)。
全部幂等。
"""

from __future__ import annotations

from typing import Any

_DRAFT_VERSIONS_DDL = """
CREATE TABLE IF NOT EXISTS writing_draft_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    draft TEXT NOT NULL,
    char_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(session_id, version)
)
"""

_DRAFT_VERSIONS_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_writing_draft_versions_session "
    "ON writing_draft_versions(session_id, version DESC)"
)


def _v53_writing_draft_versions(conn: Any) -> None:
    cursor = conn.cursor()
    cursor.execute(_DRAFT_VERSIONS_DDL)
    cursor.execute(_DRAFT_VERSIONS_INDEX_DDL)
    conn.commit()
