"""定时任务 occurrence（槽位）账本仓储。

``run_id = f"{task_id}:{scheduled_at}"`` 是幂等键。槽位级 at-most-once：

- completed / missed / skipped / unknown 的槽位永不重跑；
- failed 允许重试（同槽位 attempt 递增）；
- running 表示另一个执行者持有（崩溃后由启动恢复置 unknown）。

所有访问复用应用 WAL 连接的 ``_SQLITE_LOCK``，与 ``scheduled_tasks`` 的
仓储写法保持一致。
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

from backend.data.database import _SQLITE_LOCK, Database
from backend.utils.timezones import utc_now

logger = logging.getLogger(__name__)

STATUS_CLAIMED = "claimed"
STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_MISSED = "missed"
STATUS_SKIPPED = "skipped"
STATUS_UNKNOWN = "unknown"

#: 终态（不可再认领）。failed 是"可重试终态"，由 begin() 单独放行。
TERMINAL_STATUSES = frozenset(
    {STATUS_COMPLETED, STATUS_MISSED, STATUS_SKIPPED, STATUS_UNKNOWN}
)

_COLUMNS = (
    "run_id",
    "task_id",
    "scheduled_at",
    "status",
    "attempt",
    "error",
    "created_at",
    "updated_at",
    "finished_at",
)


def make_run_id(task_id: str, scheduled_at: int) -> str:
    """槽位幂等键。"""
    return f"{task_id}:{int(scheduled_at)}"


class ScheduledOccurrenceRepository:
    """``scheduled_occurrences`` 的 SQLite 仓储。"""

    def __init__(self, db: Database):
        self.db = db

    @contextmanager
    def _transaction(self) -> Iterator[Any]:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            if conn.in_transaction:
                raise RuntimeError(
                    "scheduled occurrences require an idle database connection"
                )
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    # ─── 认领 / 收尾 ─────────────────────────────────────────────────

    def begin(
        self,
        task_id: str,
        scheduled_at: int,
        run_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """认领一个槽位；返回行表示可以执行，None 表示不可重跑。

        可重入状态：``claimed`` / ``failed`` → ``running``（attempt+1）。
        ``completed/missed/skipped/unknown/running`` 一律拒绝。
        """
        rid = run_id or make_run_id(task_id, scheduled_at)
        now = utc_now().isoformat()
        with self._transaction() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO scheduled_occurrences
                    (run_id, task_id, scheduled_at, status, attempt, error,
                     created_at, updated_at, finished_at)
                VALUES (?, ?, ?, 'claimed', 0, NULL, ?, ?, NULL)
                """,
                (rid, task_id, int(scheduled_at), now, now),
            )
            cursor = conn.execute(
                """
                UPDATE scheduled_occurrences
                SET status = 'running',
                    attempt = attempt + 1,
                    error = NULL,
                    updated_at = ?,
                    finished_at = NULL
                WHERE run_id = ? AND status IN ('claimed', 'failed')
                """,
                (now, rid),
            )
            if cursor.rowcount == 0:
                return None
            row = conn.execute(
                "SELECT * FROM scheduled_occurrences WHERE run_id = ?", (rid,)
            ).fetchone()
        return {column: row[column] for column in _COLUMNS} if row else None

    def finish(
        self,
        run_id: str,
        *,
        status: str,
        error: Optional[str] = None,
    ) -> None:
        """写执行终态（completed / failed）。仅从 running 收尾。"""
        if status not in (STATUS_COMPLETED, STATUS_FAILED):
            raise ValueError(f"invalid finish status: {status}")
        now = utc_now().isoformat()
        with self._transaction() as conn:
            conn.execute(
                """
                UPDATE scheduled_occurrences
                SET status = ?, error = ?, updated_at = ?, finished_at = ?
                WHERE run_id = ? AND status = 'running'
                """,
                (status, (error or None)[:500] if error else None, now, now, run_id),
            )

    def record_terminal(
        self,
        task_id: str,
        scheduled_at: int,
        run_id: str,
        status: str,
        error: Optional[str] = None,
    ) -> None:
        """不执行而直接落终态（misfire skip/expire）。

        已有 claimed/failed 行时覆盖；已完成/进行中的槽位不覆盖。
        """
        if status not in (STATUS_MISSED, STATUS_SKIPPED, STATUS_UNKNOWN):
            raise ValueError(f"invalid terminal status: {status}")
        now = utc_now().isoformat()
        with self._transaction() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO scheduled_occurrences
                    (run_id, task_id, scheduled_at, status, attempt, error,
                     created_at, updated_at, finished_at)
                VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    task_id,
                    int(scheduled_at),
                    status,
                    (error or None)[:500] if error else None,
                    now,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE scheduled_occurrences
                SET status = ?, error = ?, updated_at = ?, finished_at = ?
                WHERE run_id = ? AND status IN ('claimed', 'failed')
                """,
                (
                    status,
                    (error or None)[:500] if error else None,
                    now,
                    now,
                    run_id,
                ),
            )

    # ─── 恢复 / 清理 ─────────────────────────────────────────────────

    def fail_stale_running(self, cutoff_iso: str) -> int:
        """启动恢复：把 cutoff 之前仍在 running 的槽位标记 unknown。"""
        now = utc_now().isoformat()
        with self._transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE scheduled_occurrences
                SET status = 'unknown',
                    error = COALESCE(error, 'process interrupted while running'),
                    updated_at = ?,
                    finished_at = ?
                WHERE status = 'running' AND updated_at < ?
                """,
                (now, now, cutoff_iso),
            )
            return cursor.rowcount if hasattr(cursor, "rowcount") else 0

    def prune(self, before_iso: str, limit: int = 5000) -> int:
        """清理 ``finished_at``（或 updated_at）早于 cutoff 的记录。"""
        with self._transaction() as conn:
            cursor = conn.execute(
                """
                DELETE FROM scheduled_occurrences
                WHERE run_id IN (
                    SELECT run_id FROM scheduled_occurrences
                    WHERE COALESCE(finished_at, updated_at) < ?
                    ORDER BY COALESCE(finished_at, updated_at) ASC
                    LIMIT ?
                )
                """,
                (before_iso, int(limit)),
            )
            return cursor.rowcount if hasattr(cursor, "rowcount") else 0

    def prune_over_limit(self, max_rows: int) -> int:
        """按条数清理：终态记录按时间倒序只保留最新 ``max_rows`` 条。

        running/claimed 行不受条数策略影响（由时间策略与启动恢复处置）。
        """
        with self._transaction() as conn:
            cursor = conn.execute(
                """
                DELETE FROM scheduled_occurrences
                WHERE run_id IN (
                    SELECT run_id FROM scheduled_occurrences
                    WHERE status NOT IN ('running', 'claimed')
                    ORDER BY COALESCE(finished_at, updated_at) DESC
                    LIMIT -1 OFFSET ?
                )
                """,
                (int(max_rows),),
            )
            return cursor.rowcount if hasattr(cursor, "rowcount") else 0

    # ─── 查询（诊断）───────────────────────────────────────────────────

    def get(self, run_id: str) -> Optional[Dict[str, Any]]:
        with _SQLITE_LOCK:
            row = self.db.get_connection().execute(
                "SELECT * FROM scheduled_occurrences WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return {column: row[column] for column in _COLUMNS} if row else None

    def list_recent(
        self,
        task_id: Optional[str] = None,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        with _SQLITE_LOCK:
            if task_id is None:
                rows = self.db.get_connection().execute(
                    """
                    SELECT * FROM scheduled_occurrences
                    ORDER BY scheduled_at DESC LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            else:
                rows = self.db.get_connection().execute(
                    """
                    SELECT * FROM scheduled_occurrences
                    WHERE task_id = ?
                    ORDER BY scheduled_at DESC LIMIT ?
                    """,
                    (task_id, int(limit)),
                ).fetchall()
        return [{column: row[column] for column in _COLUMNS} for row in rows]

    def counts_by_status(self) -> Dict[str, int]:
        with _SQLITE_LOCK:
            rows = self.db.get_connection().execute(
                "SELECT status, COUNT(*) AS n FROM scheduled_occurrences "
                "GROUP BY status"
            ).fetchall()
        return {str(row["status"]): int(row["n"]) for row in rows}
