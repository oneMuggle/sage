"""Off-Peak 闲时任务 SQLite 持久化层。

所有访问通过 ``Database`` 的 WAL-mode 连接，与项目其他 Repository
保持一致的锁和事务模式。
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import List, Optional

from backend.data.database import get_database
from backend.domain.execution_conditions import IdleLevel
from backend.domain.off_peak import OffPeakStatus, OffPeakTask
from backend.domain.time_utils import utc_now

logger = logging.getLogger(__name__)

#: 失败重试指数退避：30s 起步，翻倍增长，15 分钟封顶。
RETRY_BASE_SECONDS = 30
RETRY_CAP_SECONDS = 900

#: 公平认领的候选窗口倍数：先取 limit*N 条候选，再按会话轮转挑选。
#: 限制窗口避免全表扫描，同时给轮转足够的选择空间。
FAIRNESS_WINDOW_FACTOR = 50


def _round_robin_by_session(tasks: List[OffPeakTask], limit: int) -> List[OffPeakTask]:
    """按会话轮转选取任务（会话内保持 created_at 顺序）。

    候选列表已按 created_at 升序；dict 插入序即会话最早任务的出现序。
    """
    if limit <= 0:
        return []
    queues: List[List[OffPeakTask]] = []
    index: dict = {}
    for task in tasks:
        pos = index.get(task.session_id)
        if pos is None:
            index[task.session_id] = len(queues)
            queues.append([task])
        else:
            queues[pos].append(task)

    selected: List[OffPeakTask] = []
    while len(selected) < limit:
        progressed = False
        for queue in queues:
            if len(selected) >= limit:
                break
            if queue:
                selected.append(queue.pop(0))
                progressed = True
        if not progressed:
            break
    return selected


def _retry_backoff_seconds(retry_count: int) -> int:
    """第 ``retry_count`` 次失败后的退避秒数（retry_count 从 1 开始）。"""
    exponent = max(0, int(retry_count) - 1)
    return min(RETRY_BASE_SECONDS * (2 ** exponent), RETRY_CAP_SECONDS)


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
                retry_count, max_retries, priority, next_retry_at, result_session_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                int(task.priority),
                (
                    task.next_retry_at.isoformat()
                    if task.next_retry_at
                    else None
                ),
                task.result_session_id,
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

    def list_all(
        self,
        status: Optional[OffPeakStatus] = None,
        limit: int = 50,
    ) -> List[OffPeakTask]:
        """跨会话列出任务（任务中心 / 诊断用）。"""
        conn = self.db.get_connection()
        if status is not None:
            rows = conn.execute(
                """
                SELECT * FROM off_peak_tasks
                WHERE status = ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (status.value, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM off_peak_tasks
                ORDER BY created_at DESC LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [self._decode(r) for r in rows]

    def find_queued_by_title(
        self, session_id: str, title: str
    ) -> Optional[OffPeakTask]:
        """查找同会话同标题的 QUEUED 任务（最新胜去重用）。"""
        conn = self.db.get_connection()
        row = conn.execute(
            """
            SELECT * FROM off_peak_tasks
            WHERE session_id = ? AND title = ? AND status = 'queued'
            ORDER BY created_at ASC LIMIT 1
            """,
            (session_id, title),
        ).fetchone()
        return self._decode(row) if row is not None else None

    def update_queued(
        self,
        task_id: str,
        prompt: str,
        idle_level_required: IdleLevel,
        resume_session: bool,
        max_retries: int,
        priority: Optional[int] = None,
    ) -> bool:
        """更新 QUEUED 任务的执行参数（保持 created_at 队列位置）。"""
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE off_peak_tasks
            SET prompt = ?, idle_level_required = ?, resume_session = ?,
                max_retries = ?, priority = COALESCE(?, priority)
            WHERE task_id = ? AND status = 'queued'
            """,
            (
                prompt,
                idle_level_required.value,
                1 if resume_session else 0,
                int(max_retries),
                int(priority) if priority is not None else None,
                task_id,
            ),
        )
        conn.commit()
        return cursor.rowcount > 0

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
                  AND (next_retry_at IS NULL OR next_retry_at <= ?)
                ORDER BY priority DESC, created_at ASC
                LIMIT ?
                """,
                (*eligible_levels, now_iso, max(int(limit) * FAIRNESS_WINDOW_FACTOR, int(limit))),
            ).fetchall()

            candidates = [self._decode(row) for row in rows]
            selected = _round_robin_by_session(candidates, int(limit))

            claimed = []
            for task in selected:
                cursor = conn.execute(
                    """
                    UPDATE off_peak_tasks
                    SET status = 'running', started_at = ?
                    WHERE task_id = ? AND status = 'queued'
                    """,
                    (now_iso, task.task_id),
                )
                if not hasattr(cursor, "rowcount") or cursor.rowcount == 0:
                    continue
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

    def mark_completed(
        self, task_id: str, result_session_id: Optional[str] = None
    ) -> None:
        """标记任务完成（记录实际执行的会话 ID）。"""
        conn = self.db.get_connection()
        now_iso = utc_now().isoformat()
        conn.execute(
            """
            UPDATE off_peak_tasks
            SET status = 'completed', completed_at = ?,
                result_session_id = COALESCE(?, result_session_id)
            WHERE task_id = ? AND status = 'running'
            """,
            (now_iso, result_session_id, task_id),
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
            SET status = 'queued', retry_count = ?, started_at = NULL,
                next_retry_at = ?
            WHERE task_id = ?
            """,
            (
                new_count,
                (
                    utc_now() + timedelta(
                        seconds=_retry_backoff_seconds(new_count)
                    )
                ).isoformat(),
                task_id,
            ),
        )
        conn.commit()
        return new_count

    def recover_interrupted(self) -> List[str]:
        """启动时恢复被中断的任务（running → queued）。

        - 进程崩溃同样消耗一次重试机会（retry_count 递增），避免反复崩溃
          导致无限重试；
        - 超过 ``max_retries`` 的任务直接落 FAILED；
        - 其余任务带指数退避转入 queued。

        返回被重新排队的 task_id 列表。
        """
        conn = self.db.get_connection()
        rows = conn.execute(
            "SELECT task_id, retry_count, max_retries FROM off_peak_tasks "
            "WHERE status = 'running'"
        ).fetchall()
        if not rows:
            return []

        now = utc_now()
        recovered: List[str] = []
        for row in rows:
            new_count = row["retry_count"] + 1
            if new_count > row["max_retries"]:
                conn.execute(
                    """
                    UPDATE off_peak_tasks
                    SET status = 'failed', completed_at = ?,
                        error = 'process interrupted (max retries exceeded)'
                    WHERE task_id = ?
                    """,
                    (now.isoformat(), row["task_id"]),
                )
                logger.warning(
                    "Off-peak task %s failed after %d interrupted attempts",
                    row["task_id"], new_count,
                )
                continue
            conn.execute(
                """
                UPDATE off_peak_tasks
                SET status = 'queued', started_at = NULL, retry_count = ?,
                    next_retry_at = ?
                WHERE task_id = ?
                """,
                (
                    new_count,
                    (
                        now + timedelta(
                            seconds=_retry_backoff_seconds(new_count)
                        )
                    ).isoformat(),
                    row["task_id"],
                ),
            )
            recovered.append(row["task_id"])
        conn.commit()
        logger.info("Recovered %d interrupted off-peak task(s)", len(recovered))
        return recovered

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
            priority=int(row["priority"] or 0),
            next_retry_at=(
                datetime.fromisoformat(row["next_retry_at"])
                if row["next_retry_at"]
                else None
            ),
            result_session_id=row["result_session_id"],
        )
