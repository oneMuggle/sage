"""Off-Peak 闲时任务 SQLite 持久化层。

所有访问通过 ``Database`` 的 WAL-mode 连接，与项目其他 Repository
保持一致的锁和事务模式。
"""

from __future__ import annotations

import logging
import os
import socket
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Iterator, List, Optional

from backend.data.database import _SQLITE_LOCK, get_database
from backend.domain.execution_conditions import IdleLevel
from backend.domain.off_peak import (
    OffPeakQueueFullError,
    OffPeakStatus,
    OffPeakTask,
    compute_dedupe_key,
)
from backend.domain.time_utils import utc_now

logger = logging.getLogger(__name__)

#: 失败重试指数退避：30s 起步，翻倍增长，15 分钟封顶。
RETRY_BASE_SECONDS = 30
RETRY_CAP_SECONDS = 900

#: 运行中认领租约（秒）。进程卡死时由调度 tick 回收为 queued，
#: 不消耗重试次数（区别于进程崩溃恢复）。
OFF_PEAK_CLAIM_LEASE_SECONDS = 600

#: 本进程认领标识（用于诊断"谁持有这条任务"）。
CLAIM_OWNER = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

#: 公平认领的候选窗口倍数：先取 limit*N 条候选，再按会话轮转挑选。
#: 限制窗口避免全表扫描，同时给轮转足够的选择空间。
FAIRNESS_WINDOW_FACTOR = 50

#: O7：优先级只提供有界 head start——每高 1 点相当于早创建 15 秒，
#: 低优先级任务等待足够久后仍能竞争，避免严格 priority 饿死。
PRIORITY_HEAD_START_SECONDS = 15.0


def _effective_queue_key(task: OffPeakTask) -> float:
    """有界抢占排序键：创建时间减去 priority × head start。"""
    return task.created_at.timestamp() - (
        float(task.priority) * PRIORITY_HEAD_START_SECONDS
    )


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


def _row_get(row, key: str, default=None):
    """兼容旧测试桩/旧 schema：缺失列按默认值读取。"""
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


def _retry_backoff_seconds(retry_count: int) -> int:
    """第 ``retry_count`` 次失败后的退避秒数（retry_count 从 1 开始）。"""
    exponent = max(0, int(retry_count) - 1)
    return min(RETRY_BASE_SECONDS * (2 ** exponent), RETRY_CAP_SECONDS)


class OffPeakRepository:
    """SQLite-backed off_peak_tasks CRUD + claim 语义。"""

    def __init__(self) -> None:
        self.db = get_database()

    @contextmanager
    def _transaction(self) -> Iterator[object]:
        """BEGIN IMMEDIATE 事务：整个事务期间持有共享 SQLite 锁。

        与 ``ScheduledOccurrenceRepository._transaction`` 同款：连接是全库
        共享的单连接，事务跨越多个语句时必须持锁，否则其他线程的单条语句
        会插入/提前提交本事务（review M2）。
        """
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            if conn.in_transaction:
                raise RuntimeError(
                    "off-peak transactions require an idle database connection"
                )
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def create(self, task: OffPeakTask) -> OffPeakTask:
        """创建新的闲时任务。"""
        conn = self.db.get_connection()
        self._insert(conn, task)
        conn.commit()
        logger.info("Created off-peak task: %s", task.task_id)
        return task

    @staticmethod
    def _insert(conn, task: OffPeakTask) -> None:
        conn.execute(
            """
            INSERT INTO off_peak_tasks (
                task_id, session_id, title, prompt, status,
                idle_level_required, created_at, resume_session,
                retry_count, max_retries, priority, next_retry_at,
                result_session_id, claimed_at, claim_owner, lease_expires_at,
                max_runtime_seconds, max_tokens, dedupe_key, failure_kind
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                task.claimed_at.isoformat() if task.claimed_at else None,
                task.claim_owner,
                (
                    task.lease_expires_at.isoformat()
                    if task.lease_expires_at
                    else None
                ),
                task.max_runtime_seconds,
                task.max_tokens,
                task.dedupe_key,
                task.failure_kind,
            ),
        )

    def create_or_touch(
        self,
        task: OffPeakTask,
        max_queued: Optional[int] = None,
    ) -> OffPeakTask:
        """原子地"去重合并或创建"（O4 / O11）。

        同一事务内按内容去重键（session + 规范化 prompt）查找：

        - RUNNING 命中：观察者模式 —— 直接返回在飞任务，不新建不修改，
          重复提交与实际执行合并为同一任务；
        - QUEUED 命中：最新胜 —— 更新执行参数（含标题），保持队列位置；
        - 未命中：检查 QUEUED 上限后插入。

        并发提交由 BEGIN IMMEDIATE 串行化，不会绕过上限或产生内容重复。
        """
        dedupe_key = task.dedupe_key or compute_dedupe_key(
            task.session_id, task.prompt
        )
        task.dedupe_key = dedupe_key
        refreshed_id: Optional[str] = None
        with self._transaction() as conn:
            row = conn.execute(
                """
                SELECT task_id, status FROM off_peak_tasks
                WHERE dedupe_key = ? AND status IN ('queued', 'running')
                ORDER BY created_at ASC LIMIT 1
                """,
                (dedupe_key,),
            ).fetchone()
            if row is not None:
                refreshed_id = row["task_id"]
                if row["status"] == "queued":
                    conn.execute(
                        """
                        UPDATE off_peak_tasks
                        SET title = ?, prompt = ?, idle_level_required = ?,
                            resume_session = ?, max_retries = ?, priority = ?,
                            max_runtime_seconds = ?, max_tokens = ?
                        WHERE task_id = ? AND status = 'queued'
                        """,
                        (
                            task.title,
                            task.prompt,
                            task.idle_level_required.value,
                            1 if task.resume_session else 0,
                            int(task.max_retries),
                            int(task.priority),
                            task.max_runtime_seconds,
                            task.max_tokens,
                            refreshed_id,
                        ),
                    )
                # RUNNING 命中：不改任何列（观察者合并）。
            else:
                if max_queued is not None:
                    count_row = conn.execute(
                        """
                        SELECT COUNT(*) AS n FROM off_peak_tasks
                        WHERE session_id = ? AND status = 'queued'
                        """,
                        (task.session_id,),
                    ).fetchone()
                    if int(count_row["n"]) >= int(max_queued):
                        raise OffPeakQueueFullError(
                            "off-peak queue full for session"
                        )
                self._insert(conn, task)
        if refreshed_id is not None:
            return self.get(refreshed_id) or task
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

    def find_active_by_dedupe_key(
        self, dedupe_key: str
    ) -> Optional[OffPeakTask]:
        """查找同内容去重键的在飞/排队任务（O11 合并候选）。

        活跃 = QUEUED 或 RUNNING；终态任务不参与去重。
        """
        conn = self.db.get_connection()
        row = conn.execute(
            """
            SELECT * FROM off_peak_tasks
            WHERE dedupe_key = ? AND status IN ('queued', 'running')
            ORDER BY created_at ASC LIMIT 1
            """,
            (dedupe_key,),
        ).fetchone()
        return self._decode(row) if row is not None else None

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

        now_iso = utc_now().isoformat()
        expires_iso = (
            utc_now() + timedelta(seconds=OFF_PEAK_CLAIM_LEASE_SECONDS)
        ).isoformat()

        claimed: List[OffPeakTask] = []
        with self._transaction() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM off_peak_tasks
                WHERE status = 'queued'
                  AND idle_level_required IN ({placeholders})
                  AND (next_retry_at IS NULL OR next_retry_at <= ?)
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (*eligible_levels, now_iso, max(int(limit) * FAIRNESS_WINDOW_FACTOR, int(limit))),
            ).fetchall()

            candidates = [self._decode(row) for row in rows]
            # O7：有界 head start 排序（低优先级等待够久仍可被选中）。
            candidates.sort(key=_effective_queue_key)
            selected = _round_robin_by_session(candidates, int(limit))

            for task in selected:
                cursor = conn.execute(
                    """
                    UPDATE off_peak_tasks
                    SET status = 'running', started_at = ?,
                        claimed_at = ?, claim_owner = ?, lease_expires_at = ?
                    WHERE task_id = ? AND status = 'queued'
                    """,
                    (now_iso, now_iso, CLAIM_OWNER, expires_iso, task.task_id),
                )
                if not hasattr(cursor, "rowcount") or cursor.rowcount == 0:
                    continue
                task.status = OffPeakStatus.RUNNING
                task.started_at = utc_now()
                task.claimed_at = datetime.fromisoformat(now_iso)
                task.claim_owner = CLAIM_OWNER
                task.lease_expires_at = datetime.fromisoformat(expires_iso)
                claimed.append(task)
        if claimed:
            logger.info("Claimed %d off-peak task(s)", len(claimed))
        return claimed

    def renew_claim(
        self, task_id: str, lease_seconds: int = OFF_PEAK_CLAIM_LEASE_SECONDS
    ) -> bool:
        """执行期间续约 running 任务的 lease（review H2）。

        只续约本进程持有的任务；返回是否命中。
        """
        expires = (
            utc_now() + timedelta(seconds=lease_seconds)
        ).isoformat()
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE off_peak_tasks
            SET lease_expires_at = ?
            WHERE task_id = ? AND status = 'running' AND claim_owner = ?
            """,
            (expires, task_id, CLAIM_OWNER),
        )
        conn.commit()
        return cursor.rowcount > 0

    def recover_stale_claims(self) -> int:
        """回收租约过期的运行中任务（O1：进程卡死，不消耗重试）。

        调度 tick 每轮先调用；返回回收条数。
        """
        now_iso = utc_now().isoformat()
        count = 0
        with self._transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE off_peak_tasks
                SET status = 'queued', started_at = NULL,
                    claimed_at = NULL, claim_owner = NULL, lease_expires_at = NULL
                WHERE status = 'running'
                  AND lease_expires_at IS NOT NULL
                  AND lease_expires_at < ?
                """,
                (now_iso,),
            )
            count = cursor.rowcount if hasattr(cursor, "rowcount") else 0
        if count:
            logger.warning(
                "Recovered %d stale off-peak claim(s) back to queued", count
            )
        return count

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
                result_session_id = COALESCE(?, result_session_id),
                claimed_at = NULL, claim_owner = NULL, lease_expires_at = NULL
            WHERE task_id = ? AND status = 'running'
            """,
            (now_iso, result_session_id, task_id),
        )
        conn.commit()

    def mark_failed(
        self,
        task_id: str,
        error: str,
        failure_kind: Optional[str] = None,
    ) -> None:
        """标记任务失败；``failure_kind`` 记录 permanent / dead_letter。"""
        conn = self.db.get_connection()
        now_iso = utc_now().isoformat()
        conn.execute(
            """
            UPDATE off_peak_tasks
            SET status = 'failed', completed_at = ?, error = ?,
                failure_kind = ?,
                claimed_at = NULL, claim_owner = NULL, lease_expires_at = NULL
            WHERE task_id = ? AND status = 'running'
            """,
            (now_iso, error, failure_kind, task_id),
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

    def cancel_running_owned(self, task_id: str) -> bool:
        """取消本进程持有的 RUNNING 任务（O8）。

        仅当 ``claim_owner`` 为本进程时生效，避免把其它实例正在跑的任务
        标记为取消而后台仍继续产生副作用。
        """
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE off_peak_tasks
            SET status = 'cancelled', completed_at = ?,
                claimed_at = NULL, claim_owner = NULL, lease_expires_at = NULL
            WHERE task_id = ? AND status = 'running' AND claim_owner = ?
            """,
            (utc_now().isoformat(), task_id, CLAIM_OWNER),
        )
        conn.commit()
        return cursor.rowcount > 0

    def increment_retry(
        self, task_id: str, error: Optional[str] = None
    ) -> int:
        """递增重试计数并重置为 QUEUED。返回新的 retry_count。

        超过 max_retries 时标记 FAILED 并返回 -1。``error`` 会写入
        error 列（排队期间也保留最近一次失败原因，供诊断/UI 展示）。
        """
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT retry_count, max_retries FROM off_peak_tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            return -1

        failure_message = error or "max retries exceeded"
        new_count = row["retry_count"] + 1
        if new_count > row["max_retries"]:
            conn.execute(
                """
                UPDATE off_peak_tasks
                SET status = 'failed', completed_at = ?,
                    error = ?, failure_kind = 'dead_letter',
                    claimed_at = NULL, claim_owner = NULL, lease_expires_at = NULL
                WHERE task_id = ?
                """,
                (utc_now().isoformat(), failure_message, task_id),
            )
            conn.commit()
            return -1

        conn.execute(
            """
            UPDATE off_peak_tasks
            SET status = 'queued', retry_count = ?, started_at = NULL,
                next_retry_at = ?, error = ?, failure_kind = NULL,
                claimed_at = NULL, claim_owner = NULL, lease_expires_at = NULL
            WHERE task_id = ?
            """,
            (
                new_count,
                (
                    utc_now() + timedelta(
                        seconds=_retry_backoff_seconds(new_count)
                    )
                ).isoformat(),
                failure_message,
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
                        error = 'process interrupted (max retries exceeded)',
                        failure_kind = 'dead_letter',
                        claimed_at = NULL, claim_owner = NULL,
                        lease_expires_at = NULL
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
                    next_retry_at = ?, failure_kind = NULL,
                    claimed_at = NULL, claim_owner = NULL, lease_expires_at = NULL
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

    def requeue(self, task_id: str) -> bool:
        """复活 FAILED 任务（O12 死信重排）。

        重置为 QUEUED 并清空重试计数/错误/失败分类，让死信以全新
        重试预算重新入队。仅 ``status = 'failed'`` 可复活。
        """
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE off_peak_tasks
            SET status = 'queued', retry_count = 0,
                started_at = NULL, completed_at = NULL,
                next_retry_at = NULL, error = NULL, failure_kind = NULL,
                result_session_id = NULL,
                claimed_at = NULL, claim_owner = NULL, lease_expires_at = NULL
            WHERE task_id = ? AND status = 'failed'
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
            claimed_at=(
                datetime.fromisoformat(_row_get(row, "claimed_at"))
                if _row_get(row, "claimed_at")
                else None
            ),
            claim_owner=_row_get(row, "claim_owner"),
            lease_expires_at=(
                datetime.fromisoformat(_row_get(row, "lease_expires_at"))
                if _row_get(row, "lease_expires_at")
                else None
            ),
            max_runtime_seconds=(
                int(_row_get(row, "max_runtime_seconds"))
                if _row_get(row, "max_runtime_seconds") is not None
                else None
            ),
            max_tokens=(
                int(_row_get(row, "max_tokens"))
                if _row_get(row, "max_tokens") is not None
                else None
            ),
            dedupe_key=_row_get(row, "dedupe_key"),
            failure_kind=_row_get(row, "failure_kind"),
        )
