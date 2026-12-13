# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""v44：后台作业进程身份双因子（J10）。

``background_jobs`` 增加：

- ``pid``：进程型作业登记时记录的宿主 PID（协程型作业为 NULL）。
- ``proc_start_token``：登记时捕获的进程启动令牌
  （``backend.tools.subprocess_util.process_start_token`` 的返回值，
  如 Linux ``<boot_id>:<starttime ticks>``）。机器重启 / PID 复用后
  令牌必然不等，重启恢复时据此拒绝向「同名不同进程」发信号。

存量行两列为 NULL：恢复路径将按旧逻辑（无 pid → ``lost``）对账。

幂等：PRAGMA table_info 判列后再 ALTER。
"""

from __future__ import annotations

from typing import Any


def _add_column(cursor: Any, table: str, column: str, ddl: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    columns = {row["name"] for row in cursor.fetchall()}
    if column not in columns:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def _v44_background_jobs_process_identity(conn: Any) -> None:
    cursor = conn.cursor()

    cursor.execute(
        "SELECT name FROM sqlite_master " "WHERE type='table' AND name='background_jobs'"
    )
    if not cursor.fetchone():
        return

    _add_column(cursor, "background_jobs", "pid", "pid INTEGER")
    _add_column(cursor, "background_jobs", "proc_start_token", "proc_start_token TEXT")

    conn.commit()
