# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v32 — ``orch_lanes`` 增加 ``run_id`` 列（并发 run 隔离，2026-12-05）。

背景：``orch_lanes`` 此前只有 ``lane_id``（主键）与 ``task_id``，聊天子任务的
lane 键为 ``lane-<t1..tN>``，不同 run 的同名任务会 ``INSERT OR REPLACE``
互相覆盖；崩溃恢复也只能经 ``orch_tasks.task_id`` 反查 run（``LIMIT 1``
归属不定）。本迁移新增 ``run_id`` 列并提供 ``(run_id, task_id)`` 索引，
旧行保持 NULL（读侧回退旧语义）。

版本说明：v30 被 #3502（任务系统正确性）占用、v31 被 #3510（定时任务槽位
账本）占用，本迁移顺延为 v32。

幂等：PRAGMA 检查列存在性；索引 IF NOT EXISTS。
"""

from __future__ import annotations

from typing import Any


def _v32_lane_run_id(conn: Any) -> None:
    """Add ``run_id`` to ``orch_lanes`` + ``(run_id, task_id)`` index."""
    cursor = conn.cursor()
    # 旧库（如 v10 迁移测试的最小 schema）可能尚无 orch_lanes —— 表由
    # init_db 的幂等 DDL 建出，迁移对缺表必须容忍（跳过而非报错）。
    table = cursor.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='orch_lanes'"
    ).fetchone()
    if table is None:
        return
    columns = {row[1] for row in cursor.execute("PRAGMA table_info(orch_lanes)")}
    if "run_id" not in columns:
        cursor.execute("ALTER TABLE orch_lanes ADD COLUMN run_id TEXT")
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_orch_lanes_by_run "
        "ON orch_lanes(run_id, task_id)"
    )
    conn.commit()


__all__ = ["_v32_lane_run_id"]
