"""v26 — task_run_ledger 表（TEC M4.3 可观测层）。

记录每次任务执行的完整生命周期：启动、状态变迁、终态、用量。
为前端时间线 UI 提供数据源。

字段：
- id: TEXT PK — 运行唯一 ID（UUID）
- task_kind: TEXT — 任务来源类型（goal/evolution/reminder/health_check/scheduled）
- task_name: TEXT — 任务名称
- state: TEXT — 当前/最终状态（pending/running/completed/failed/cancelled）
- started_at: INTEGER — 启动时间戳（毫秒 epoch）
- ended_at: INTEGER — 终态时间戳（毫秒 epoch，可空）
- tokens_used: INTEGER — 实际消耗 token（可空）
- seconds_used: REAL — 实际消耗秒数（可空）
- error: TEXT — 错误信息（可空）
- session_id: TEXT — 关联会话 ID（可空）
- created_at: INTEGER — 记录创建时间戳

索引：
- idx_run_ledger_state: 按状态查询（恢复扫描用）
- idx_run_ledger_started_at: 按时间排序（UI 时间线用）
"""

from __future__ import annotations

from typing import Any


def _v26_task_run_ledger(conn: Any) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS task_run_ledger (
            id TEXT PRIMARY KEY,
            task_kind TEXT NOT NULL,
            task_name TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'pending',
            started_at INTEGER,
            ended_at INTEGER,
            tokens_used INTEGER,
            seconds_used REAL,
            error TEXT,
            session_id TEXT,
            created_at INTEGER NOT NULL DEFAULT (strftime('%s', 'now') * 1000)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_run_ledger_state "
        "ON task_run_ledger(state)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_run_ledger_started_at "
        "ON task_run_ledger(started_at DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_run_ledger_kind "
        "ON task_run_ledger(task_kind)"
    )
