"""Off-Peak 闲时任务 SQLite 持久化层。

所有访问通过 ``Database`` 的 WAL-mode 连接，与项目其他 Repository
保持一致的锁和事务模式。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import List, Optional

from backend.data.database import get_database
from backend.domain.execution_conditions import IdleLevel
from backend.domain.off_peak import OffPeakStatus, OffPeakTask
from backend.domain.time_utils import utc_now

logger = logging.getLogger(__name__)


class OffPeakRepository:
    """SQLite-backed off_peak_tasks CRUD + claim 语义。"""

    def __init__(self) -> None:
        self.db = get_database()

    def create(self, task: OffPeakTask) -> OffPeakTask:
        """创建新的闲时任务。"""
        conn = self.db.get_connection()
        conn.execute(
            """
            INSERT INTO off_peak_tasks (
                task_id, session_id, title, prompt, status,
                idle_level_required, created_at, resume_session,
                retry_count, max_retries
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task.task_id,
                task.session_id,
                task.title,
                task.prompt,
                task.status.value,
                task.idle_level_required.value,
                task.created_at.isoformat(),
                1 if task.resume_session else 0,
                task.retry_count,
                task.max_retries,
            ),
        )
        conn.commit()
        logger.info("Created off-peak task: %s", task.task_id)
        return task

    def get(self, task_id: str) -> Optional[OffPeakTask]:
        """按 task_id 查询。"""
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM off_peak_tasks WHERE task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            return None
        return self._decode(row)

    def list_by_session(
        self,
        session_id: str,
        status: Optional[OffPeakStatus] = None,
        limit: int = 50,
    ) -> List[OffPeakTask]:
        """按会话列出任务。"""
        conn = self.db.get_connection()
        if status is not None:
            rows = conn.execute(
                """
                SELECT * FROM off_peak_tasks
                WHERE session_id = ? AND status = ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (session_id, status.value, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM off_peak_tasks
                WHERE session_id = ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (session_id, limit),
            ).fetchall()
        return [self._decode(r) for r in rows]

    def claim_due(
        self,
        idle_level: IdleLevel,
        limit: int = 2,
    ) -> List[OffPeakTask]:
        """Claim 满足 idle level 的排队任务（CAS 原子操作）。

        idle_level 层次：NONE < SHORT < DEEP。
        任务的 idle_level_required 必须 <= 当前 idle_level 才能被 claim。
        """
        idle_order = {IdleLevel.NONE: 0, IdleLevel.SHORT: 1, IdleLevel.DEEP: 2}
        current_level_val = idle_order[idle_level]

        eligible_levels = [
            lvl.value
            for lvl in IdleLevel
            if idle_order[lvl] <= current_level_val
        ]

        if not eligible_levels:
            return []

        placeholders = ",".join("?" for _ in eligible_levels)
        conn = self.db.get_connection()

        now_iso = utc_now().isoformat()

        conn.execute("BEGIN IMMEDIATE")
        try:
            rows = conn.execute(
                f"""
                SELECT * FROM off_peak_tasks
                WHERE status = 'queued'
                  AND idle_level_required IN ({placeholders})
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (*eligible_levels, limit),
            ).fetchall()

            claimed = []
            for row in rows:
                task = self._decode(row)
                conn.execute(
                    """
                    UPDATE off_peak_tasks
                    SET status = 'running', started_at = ?
                    WHERE task_id = ? AND status = 'queued'
                    """,
                    (now_iso, task.task_id),
                )
                task.status = OffPeakStatus.RUNNING
                task.started_at = utc_now()
                claimed.append(task)

            conn.commit()
            if claimed:
                logger.info("Claimed %d off-peak task(s)", len(claimed))
            return claimed
        except BaseException:
            conn.rollback()
            raise

    def mark_completed(self, task_id: str) -> None:
        """标记任务完成。"""
        conn = self.db.get_connection()
        now_iso = utc_now().isoformat()
        conn.execute(
            """
            UPDATE off_peak_tasks
            SET status = 'completed', completed_at = ?
            WHERE task_id = ? AND status = 'running'
            """,
            (now_iso, task_id),
        )
        conn.commit()

    def mark_failed(self, task_id: str, error: str) -> None:
        """标记任务失败。"""
        conn = self.db.get_connection()
        now_iso = utc_now().isoformat()
        conn.execute(
            """
            UPDATE off_peak_tasks
            SET status = 'failed', completed_at = ?, error = ?
            WHERE task_id = ? AND status = 'running'
            """,
            (now_iso, error, task_id),
        )
        conn.commit()

    def cancel(self, task_id: str) -> bool:
        """取消任务（仅 QUEUED 状态可取消）。返回是否成功。"""
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE off_peak_tasks
            SET status = 'cancelled', completed_at = ?
            WHERE task_id = ? AND status = 'queued'
            """,
            (utc_now().isoformat(), task_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def increment_retry(self, task_id: str) -> int:
        """递增重试计数并重置为 QUEUED。返回新的 retry_count。

        超过 max_retries 时标记 FAILED 并返回 -1。
        """
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT retry_count, max_retries FROM off_peak_tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            return -1

        new_count = row["retry_count"] + 1
        if new_count > row["max_retries"]:
            conn.execute(
                """
                UPDATE off_peak_tasks
                SET status = 'failed', completed_at = ?,
                    error = 'max retries exceeded'
                WHERE task_id = ?
                """,
                (utc_now().isoformat(), task_id),
            )
            conn.commit()
            return -1

        conn.execute(
            """
            UPDATE off_peak_tasks
            SET status = 'queued', retry_count = ?, started_at = NULL
            WHERE task_id = ?
            """,
            (new_count, task_id),
        )
        conn.commit()
        return new_count

    def recover_interrupted(self) -> List[str]:
        """启动时恢复被中断的任务（running → queued）。

        返回被恢复的 task_id 列表。
        """
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT task_id FROM off_peak_tasks WHERE status = 'running'"
        ).fetchall()
        if not rows:
            return []

        task_ids = [r["task_id"] for r in rows]
        conn.execute(
            """
            UPDATE off_peak_tasks
            SET status = 'queued', started_at = NULL
            WHERE status = 'running'
            """
        )
        conn.commit()
        logger.info("Recovered %d interrupted off-peak task(s)", len(task_ids))
        return task_ids

    def delete(self, task_id: str) -> bool:
        """删除任务（仅终态可删除）。"""
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            DELETE FROM off_peak_tasks
            WHERE task_id = ? AND status IN ('completed', 'failed', 'cancelled')
            """,
            (task_id,),
        )
        conn.commit()
        return cursor.rowcount > 0

    @staticmethod
    def _decode(row) -> OffPeakTask:
        """SQLite row → OffPeakTask。"""
        return OffPeakTask(
            task_id=row["task_id"],
            session_id=row["session_id"],
            title=row["title"],
            prompt=row["prompt"],
            status=OffPeakStatus(row["status"]),
            idle_level_required=IdleLevel(row["idle_level_required"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            started_at=(
                datetime.fromisoformat(row["started_at"])
                if row["started_at"]
                else None
            ),
            completed_at=(
                datetime.fromisoformat(row["completed_at"])
                if row["completed_at"]
                else None
            ),
            error=row["error"],
            resume_session=bool(row["resume_session"]),
            retry_count=row["retry_count"],
            max_retries=row["max_retries"],
        )
