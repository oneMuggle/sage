# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v43：后台子代理结果持久交付账本（P1-1）。

后台子代理完成/失败/取消时，结果先写 ``agent_deliveries``（write-ahead），
再尝试注入主 agent 系统提示队列：注入窗口打开 → 立即标记 ``delivered``；
窗口关闭/进程重启 → 保持 ``pending``，下一次会话轮次起始补达。

参照 openclaw owed 结果账本 / opencode job outbox 的「结果不随内存丢失」
语义；幂等键 ``(session_id, handle_id, kind)`` 保证同一结果只入账一次。

幂等：``CREATE TABLE IF NOT EXISTS`` + ``CREATE INDEX IF NOT EXISTS``。
"""

from __future__ import annotations

from typing import Any


def _v43_agent_deliveries(conn: Any) -> None:
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_deliveries (
            delivery_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            stream_id TEXT,
            handle_id TEXT NOT NULL,
            job_id TEXT,
            kind TEXT NOT NULL,
            description TEXT NOT NULL,
            content TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at INTEGER NOT NULL,
            delivered_at INTEGER
        )
        """
    )
    cursor.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_deliveries_dedupe "
        "ON agent_deliveries(session_id, handle_id, kind)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_deliveries_pending "
        "ON agent_deliveries(session_id, status, created_at)"
    )
    conn.commit()
