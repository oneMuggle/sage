"""TEC M4.3 Run Ledger —— 任务执行账本。

记录每次任务执行的完整生命周期，为可观测层提供数据源。

设计决策：
- 与 notification_outbox（M0.8）类似，采用 repository 模式封装 SQL 操作。
- 不可变记录：一旦写入终态（completed/failed/cancelled），不再更新。
- 提供 begin() / finish() / fail() 三个核心方法，对应任务生命周期的三个关键节点。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any, List, Optional

from backend.services.task_core import TaskKind, TaskState

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TaskRunRecord:
    """task_run_ledger 表的只读投影。"""

    id: str
    task_kind: str
    task_name: str
    state: str
    started_at: Optional[int]
    ended_at: Optional[int]
    tokens_used: Optional[int]
    seconds_used: Optional[float]
    error: Optional[str]
    session_id: Optional[str]
    created_at: int

    @property
    def state_enum(self) -> TaskState:
        return TaskState(self.state)

    @property
    def kind_enum(self) -> TaskKind:
        return TaskKind(self.task_kind)


class TaskRunLedger:
    """任务执行账本 repository。

    线程安全：所有写操作通过 database.execute() 串行化。
    """

    def __init__(self, db: Any) -> None:
        self._db = db

    def begin(
        self,
        kind: TaskKind,
        name: str,
        session_id: Optional[str] = None,
        started_at: Optional[int] = None,
    ) -> str:
        """记录任务启动，返回 run_id。

        Args:
            kind: 任务来源类型
            name: 任务名称
            session_id: 关联会话 ID（可空）
            started_at: 启动时间戳（ms epoch），默认当前时间

        Returns:
            run_id: 新创建的运行记录 ID
        """
        import time

        run_id = str(uuid.uuid4())
        now_ms = started_at or int(time.time() * 1000)
        conn = self._db.get_connection()
        conn.execute(
            """
            INSERT INTO task_run_ledger
                (id, task_kind, task_name, state, started_at, session_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                kind.value,
                name,
                TaskState.RUNNING.value,
                now_ms,
                session_id,
                now_ms,
            ),
        )
        # 与 notification_outbox 一致：写后立即提交，避免把共享连接留在
        # 未提交事务里（其他仓库的 _transaction() 要求连接空闲）。
        conn.commit()
        logger.debug(
            "RunLedger: begin %s/%s (run_id=%s)", kind.value, name, run_id
        )
        return run_id

    def finish(
        self,
        run_id: str,
        state: TaskState = TaskState.COMPLETED,
        tokens_used: Optional[int] = None,
        seconds_used: Optional[float] = None,
        ended_at: Optional[int] = None,
    ) -> bool:
        """记录任务终态。

        Args:
            run_id: 运行记录 ID
            state: 终态（必须是 is_terminal）
            tokens_used: 实际消耗 token
            seconds_used: 实际消耗秒数
            ended_at: 终态时间戳（ms epoch），默认当前时间

        Returns:
            True 如果更新成功，False 如果 run_id 不存在或已是终态
        """
        if not state.is_terminal:
            raise ValueError(f"finish() requires terminal state, got {state}")

        import time

        now_ms = ended_at or int(time.time() * 1000)
        conn = self._db.get_connection()
        cursor = conn.execute(
            """
            UPDATE task_run_ledger
            SET state = ?, ended_at = ?, tokens_used = ?, seconds_used = ?
            WHERE id = ? AND state NOT IN (?, ?, ?)
            """,
            (
                state.value,
                now_ms,
                tokens_used,
                seconds_used,
                run_id,
                TaskState.COMPLETED.value,
                TaskState.FAILED.value,
                TaskState.CANCELLED.value,
            ),
        )
        conn.commit()
        updated = cursor.rowcount > 0 if hasattr(cursor, "rowcount") else False
        if updated:
            logger.debug(
                "RunLedger: finish %s → %s (tokens=%s, seconds=%s)",
                run_id,
                state.value,
                tokens_used,
                seconds_used,
            )
        return updated

    def fail(
        self,
        run_id: str,
        error: str,
        tokens_used: Optional[int] = None,
        seconds_used: Optional[float] = None,
        ended_at: Optional[int] = None,
    ) -> bool:
        """记录任务失败（finish 的便捷包装）。"""
        import time

        now_ms = ended_at or int(time.time() * 1000)
        conn = self._db.get_connection()
        cursor = conn.execute(
            """
            UPDATE task_run_ledger
            SET state = ?, ended_at = ?, tokens_used = ?, seconds_used = ?, error = ?
            WHERE id = ? AND state NOT IN (?, ?, ?)
            """,
            (
                TaskState.FAILED.value,
                now_ms,
                tokens_used,
                seconds_used,
                error,
                run_id,
                TaskState.COMPLETED.value,
                TaskState.FAILED.value,
                TaskState.CANCELLED.value,
            ),
        )
        conn.commit()
        updated = cursor.rowcount > 0 if hasattr(cursor, "rowcount") else False
        if updated:
            logger.debug("RunLedger: fail %s (error=%s)", run_id, error[:100])
        return updated

    def get(self, run_id: str) -> Optional[TaskRunRecord]:
        """按 run_id 查询单条记录。"""
        conn = self._db.get_connection()
        cursor = conn.execute(
            "SELECT * FROM task_run_ledger WHERE id = ?", (run_id,)
        )
        row = cursor.fetchone()
        return self._row_to_record(row) if row else None

    def list_recent(
        self,
        limit: int = 50,
        task_kind: Optional[TaskKind] = None,
        state: Optional[TaskState] = None,
    ) -> List[TaskRunRecord]:
        """查询最近的运行记录（按 started_at DESC）。"""
        query = "SELECT * FROM task_run_ledger"
        params: list = []
        conditions: list = []

        if task_kind is not None:
            conditions.append("task_kind = ?")
            params.append(task_kind.value)
        if state is not None:
            conditions.append("state = ?")
            params.append(state.value)

        if conditions:
            query += " WHERE " + " AND ".join(conditions)

        query += " ORDER BY started_at DESC LIMIT ?"
        params.append(limit)

        rows = self._db.get_connection().execute(query, tuple(params)).fetchall()
        return [self._row_to_record(r) for r in rows]

    def fail_all_running(self, error: str) -> int:
        """崩溃恢复：批量把 ``state='running'`` 行标记为 ``failed``。

        进程崩溃时 ``begin()`` 已写入但 ``finish()/fail()`` 未来得及执行，
        行会滞留在 ``'running'``。下次启动由本方法统一收口为 ``'failed'``。

        Returns:
            影响的行数。
        """
        import time

        now_ms = int(time.time() * 1000)
        conn = self._db.get_connection()
        cursor = conn.execute(
            """
            UPDATE task_run_ledger
            SET state = ?, ended_at = ?, error = ?
            WHERE state = 'running'
            """,
            (TaskState.FAILED.value, now_ms, error),
        )
        conn.commit()
        updated = cursor.rowcount if hasattr(cursor, "rowcount") else 0
        if updated:
            logger.warning(
                "RunLedger: fail_all_running marked %d orphaned row(s) as failed",
                updated,
            )
        return updated

    @staticmethod
    def _row_to_record(row: Any) -> TaskRunRecord:
        """将数据库行转换为 TaskRunRecord。"""
        return TaskRunRecord(
            id=row["id"],
            task_kind=row["task_kind"],
            task_name=row["task_name"],
            state=row["state"],
            started_at=row["started_at"],
            ended_at=row["ended_at"],
            tokens_used=row["tokens_used"],
            seconds_used=row["seconds_used"],
            error=row["error"],
            session_id=row["session_id"],
            created_at=row["created_at"],
        )


# ---------- process-wide singleton ----------

_global_ledger: Optional[TaskRunLedger] = None


def get_task_run_ledger() -> Optional[TaskRunLedger]:
    """Return the process-wide ledger if it has been initialised."""
    return _global_ledger


def init_task_run_ledger(db: Any) -> TaskRunLedger:
    """Initialise the global task run ledger."""
    global _global_ledger
    _global_ledger = TaskRunLedger(db)
    return _global_ledger
