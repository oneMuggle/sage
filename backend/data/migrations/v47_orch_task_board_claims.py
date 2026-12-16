# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v47：持久化协作任务板 claim 列 + 有界续跑计数（P2-T）。

``orch_tasks`` 增加 write-ahead claim 与续跑账本列：

- ``claim_owner``：当前执行者标识（dispatcher 开跑前写入；终态释放）；
- ``claimed_at`` / ``claim_expires_at``：claim 租约（epoch ms，租约过期可被
  其他执行者 CAS 抢占）；
- ``resume_attempts``：进程崩溃后的自动续跑次数（write-ahead 递增，先记账
  再续跑；超过上限后任务置 failed ``attempts_exhausted``）。

幂等：PRAGMA 检查列存在性；索引 IF NOT EXISTS；缺表（精简 fixture 库）跳过。
"""

from __future__ import annotations

from typing import Any

_CLAIM_COLUMNS = (
    ("claim_owner", "TEXT"),
    ("claimed_at", "INTEGER"),
    ("claim_expires_at", "INTEGER"),
    ("resume_attempts", "INTEGER NOT NULL DEFAULT 0"),
)


def _v47_orch_task_board_claims(conn: Any) -> None:
    """Add task-board claim/resume columns to ``orch_tasks``."""
    cursor = conn.cursor()
    table = cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='orch_tasks'"
    ).fetchone()
    if table is None:
        return
    columns = {row[1] for row in cursor.execute("PRAGMA table_info(orch_tasks)")}
    for name, ddl in _CLAIM_COLUMNS:
        if name not in columns:
            cursor.execute(f"ALTER TABLE orch_tasks ADD COLUMN {name} {ddl}")
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_orch_tasks_claims "
        "ON orch_tasks(run_id, claim_expires_at)"
    )
    conn.commit()


__all__ = ["_v47_orch_task_board_claims"]
