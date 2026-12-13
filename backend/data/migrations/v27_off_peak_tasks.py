"""v27 — off_peak_tasks 表（闲时任务排队系统）。

用户或 LLM 提交"闲时执行"任务，排队等待 idle level 满足后自动 dispatch。

字段：
- task_id: TEXT PK — UUID v4
- session_id: TEXT — 创建任务的会话 ID
- title: TEXT — 任务标题
- prompt: TEXT — 要执行的 prompt
- status: TEXT — queued/running/completed/failed/cancelled
- idle_level_required: TEXT — none/short/deep
- created_at: TEXT ISO — 创建时间
- started_at: TEXT ISO / NULL — 开始时间
- completed_at: TEXT ISO / NULL — 完成时间
- error: TEXT / NULL — 失败原因
- resume_session: INTEGER — 是否恢复已有会话
- retry_count: INTEGER — 已重试次数
- max_retries: INTEGER — 最大重试次数

索引：
- idx_off_peak_status: 按状态查询（claim_due 用）
- idx_off_peak_session: 按会话查询（UI 列表用）
- idx_off_peak_created: 按时间排序
"""

from __future__ import annotations

from typing import Any


def _v27_off_peak_tasks(conn: Any) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS off_peak_tasks (
            task_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            title TEXT NOT NULL,
            prompt TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued'
                CHECK(status IN ('queued','running','completed','failed','cancelled')),
            idle_level_required TEXT NOT NULL DEFAULT 'deep'
                CHECK(idle_level_required IN ('none','short','deep')),
            created_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT,
            error TEXT,
            resume_session INTEGER NOT NULL DEFAULT 0,
            retry_count INTEGER NOT NULL DEFAULT 0,
            max_retries INTEGER NOT NULL DEFAULT 3
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_off_peak_status "
        "ON off_peak_tasks(status)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_off_peak_session "
        "ON off_peak_tasks(session_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_off_peak_created "
        "ON off_peak_tasks(created_at DESC)"
    )
