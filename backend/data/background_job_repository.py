# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""``background_jobs`` 持久化仓储（v36）。

JobRegistry 的运行态快照落库，用于：

- 进程重启后把上一世代的 RUNNING/STOPPING 作业对账为 ``lost``，
  不再静默消失；
- 任务中心/诊断在内存注册表之外仍能看到最近终态与丢失作业。

写入是**节流**的：注册与终态必写，进度/输出按调用方节流。任何写失败
都不影响内存中的作业执行（fail-open）。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from backend.data.database import get_database

logger = logging.getLogger(__name__)

_COLUMNS = (
    "job_id",
    "kind",
    "label",
    "owner_session_id",
    "boot_id",
    "status",
    "started_at",
    "last_progress_at",
    "progress_reason",
    "output_path",
    "output_offset",
    "output_lossy",
    "result_summary",
    "error",
    "cause",
    "notified",
    "updated_at",
    "pid",
    "proc_start_token",
)


class BackgroundJobRepository:
    """``background_jobs`` 的读写封装。"""

    def __init__(self, db: Optional[Any] = None) -> None:
        self.db = db or get_database()

    def upsert(self, record: Dict[str, Any]) -> None:
        row = {column: record.get(column) for column in _COLUMNS}
        row["label"] = row.get("label") or ""
        row["output_offset"] = int(row.get("output_offset") or 0)
        row["output_lossy"] = 1 if row.get("output_lossy") else 0
        row["notified"] = 1 if row.get("notified") else 0
        placeholders = ", ".join("?" for _ in _COLUMNS)
        assignments = ", ".join(
            f"{c}=excluded.{c}" for c in _COLUMNS if c != "job_id"
        )
        conn = self.db.get_connection()
        conn.execute(
            f"INSERT INTO background_jobs ({', '.join(_COLUMNS)}) "
            f"VALUES ({placeholders}) "
            f"ON CONFLICT(job_id) DO UPDATE SET {assignments}",
            tuple(row[c] for c in _COLUMNS),
        )
        conn.commit()

    def touch(
        self,
        job_id: str,
        *,
        last_progress_at: Optional[float] = None,
        progress_reason: Optional[str] = None,
        output_offset: Optional[int] = None,
        output_lossy: Optional[bool] = None,
        updated_at: str,
    ) -> None:
        sets = ["updated_at = ?"]
        values: List[Any] = [updated_at]
        if last_progress_at is not None:
            sets.append("last_progress_at = ?")
            values.append(float(last_progress_at))
        if progress_reason is not None:
            sets.append("progress_reason = ?")
            values.append(progress_reason)
        if output_offset is not None:
            sets.append("output_offset = ?")
            values.append(int(output_offset))
        if output_lossy is not None:
            sets.append("output_lossy = ?")
            values.append(1 if output_lossy else 0)
        values.append(job_id)
        conn = self.db.get_connection()
        conn.execute(
            f"UPDATE background_jobs SET {', '.join(sets)} WHERE job_id = ?",
            tuple(values),
        )
        conn.commit()

    def mark_terminal(
        self,
        job_id: str,
        *,
        status: str,
        result_summary: Optional[str],
        error: Optional[str],
        cause: Optional[str],
        updated_at: str,
    ) -> None:
        conn = self.db.get_connection()
        conn.execute(
            """
            UPDATE background_jobs
            SET status = ?, result_summary = ?, error = ?, cause = ?,
                updated_at = ?
            WHERE job_id = ?
            """,
            (
                status,
                (result_summary or "")[:2000] or None,
                (error or None),
                cause,
                updated_at,
                job_id,
            ),
        )
        conn.commit()

    def mark_lost(self, job_id: str, error: str, updated_at: str) -> None:
        conn = self.db.get_connection()
        conn.execute(
            """
            UPDATE background_jobs
            SET status = 'lost', error = ?, cause = 'restart', updated_at = ?
            WHERE job_id = ? AND status IN ('pending','running','stopping')
            """,
            (error, updated_at, job_id),
        )
        conn.commit()

    def mark_notified(self, job_id: str) -> None:
        """标记完成通知已送达（J6 去重持久化）。"""
        conn = self.db.get_connection()
        conn.execute(
            "UPDATE background_jobs SET notified = 1 WHERE job_id = ?",
            (job_id,),
        )
        conn.commit()

    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM background_jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def list_active(self) -> List[Dict[str, Any]]:
        conn = self.db.get_connection()
        rows = conn.execute(
            """
            SELECT * FROM background_jobs
            WHERE status IN ('pending','running','stopping')
            ORDER BY updated_at ASC
            """
        ).fetchall()
        return [dict(row) for row in rows]

    def list_recent(self, limit: int = 100) -> List[Dict[str, Any]]:
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT * FROM background_jobs ORDER BY updated_at DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        return [dict(row) for row in rows]

    def delete(self, job_id: str) -> None:
        """删除持久化快照（内存 TTL 回收同步清理）。"""
        conn = self.db.get_connection()
        conn.execute("DELETE FROM background_jobs WHERE job_id = ?", (job_id,))
        conn.commit()


__all__ = ["BackgroundJobRepository"]
