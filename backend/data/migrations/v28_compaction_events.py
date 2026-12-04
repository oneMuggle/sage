"""v28 — compaction_events 表（上下文压缩事件遥测，M4）。

每次上下文压缩发出一条**无内容**（content-free）事件：只记压缩类型、
触发原因、结果、token 前后量与生效的压缩层，不记任何消息正文、摘要或
用户输入 —— 遥测因此可以长期保留而不泄漏对话内容。

字段：
- id: TEXT PK — UUID v4
- session_id: TEXT / NULL — 触发压缩的会话 ID（全局统计时可空）
- kind: TEXT — summary / prepared / mechanical / prune_tools / overflow
- trigger_kind: TEXT — turn_threshold / overflow / manual / prepared_splice
- outcome: TEXT — committed / aborted / failed / skipped
- tokens_before: INTEGER — 压缩前 token 估算
- tokens_after: INTEGER — 压缩后 token 估算
- layers_applied: TEXT — JSON 数组，生效的压缩层名
- created_at: INTEGER — 毫秒 Unix 时间戳

索引：
- idx_compaction_events_session: 按会话 + 时间查询
- idx_compaction_events_created: 按时间范围查询（统计接口）
"""

from __future__ import annotations

from typing import Any


def _v28_compaction_events(conn: Any) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS compaction_events (
            id TEXT PRIMARY KEY,
            session_id TEXT,
            kind TEXT NOT NULL,
            trigger_kind TEXT NOT NULL,
            outcome TEXT NOT NULL,
            tokens_before INTEGER NOT NULL DEFAULT 0,
            tokens_after INTEGER NOT NULL DEFAULT 0,
            layers_applied TEXT NOT NULL DEFAULT '[]',
            created_at INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_compaction_events_session "
        "ON compaction_events(session_id, created_at DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_compaction_events_created "
        "ON compaction_events(created_at DESC)"
    )
    conn.commit()
