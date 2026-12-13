"""SQLite persistence for scheduled tasks, replacing ``scheduled_tasks.json``.

Rows use the same dict contract as :meth:`ScheduledTask.to_dict`, so a
JSON→SQLite migration is a pure format change and the repository carries no
dependency on the dataclass (which would otherwise import back into
``backend.services.scheduler`` and form a cycle).

All access goes through the shared ``_SQLITE_LOCK`` and the application's
WAL-mode connection, so no extra locking is needed here.
"""
from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional

from backend.data.database import _SQLITE_LOCK, Database

logger = logging.getLogger(__name__)

_COLUMNS = (
    "id", "name", "type", "schedule", "session_id", "content", "enabled",
    "created_at", "last_run", "next_run", "last_attempt", "last_status",
    "last_error", "run_count", "max_runs",
    # M2 新增（参见方案 docs/plans/2026-11-06_scheduled-task-auto-execute.md §3.4）
    "mode", "last_result_message_id", "last_duration_ms",
    # Phase 1 槽位账本：失败退避重试跨重启归属原 occurrence。
    "pending_occurrence_run_id", "pending_occurrence_scheduled_at",
    # v36：per-task misfire 覆盖（NULL = 沿用全局策略）。
    "misfire_grace_ms", "misfire_on_miss",
    # v41：per-task 时区（NULL = 服务本地时区）。
    "timezone",
)

# ``schedule`` is stored as JSON text; every other column maps 1:1.
_JSON_COLUMNS = frozenset({"schedule"})


class ScheduledTaskRepository:
    def __init__(self, db: Database):
        self.db = db

    @contextmanager
    def _transaction(self) -> Iterator[Any]:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            if conn.in_transaction:
                raise RuntimeError("scheduled tasks require an idle database connection")
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    @staticmethod
    def _encode(task: Dict[str, Any]) -> Dict[str, Any]:
        row = {column: task.get(column) for column in _COLUMNS}
        for column in _JSON_COLUMNS:
            row[column] = json.dumps(row[column], ensure_ascii=False)
        row["enabled"] = 1 if row["enabled"] else 0
        # 旧行（JSON 迁移或测试 fixture）缺少 M2 字段时，用列默认值兜底。
        # mode 是 NOT NULL，缺失时回落到 'deliver'（存量行为不变）。
        if row["mode"] is None:
            row["mode"] = "deliver"
        return row

    @staticmethod
    def _decode(row: Any) -> Dict[str, Any]:
        task = {column: row[column] for column in _COLUMNS}
        for column in _JSON_COLUMNS:
            task[column] = json.loads(task[column])
        task["enabled"] = bool(task["enabled"])
        return task

    def count(self) -> int:
        with _SQLITE_LOCK:
            row = self.db.get_connection().execute(
                "SELECT COUNT(*) AS n FROM scheduled_tasks"
            ).fetchone()
        return int(row["n"])

    def list_all(self) -> List[Dict[str, Any]]:
        with _SQLITE_LOCK:
            rows = self.db.get_connection().execute(
                "SELECT * FROM scheduled_tasks ORDER BY created_at, id"
            ).fetchall()
        return [self._decode(row) for row in rows]

    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        with _SQLITE_LOCK:
            row = self.db.get_connection().execute(
                "SELECT * FROM scheduled_tasks WHERE id=?", (task_id,)
            ).fetchone()
        return self._decode(row) if row else None

    def _upsert_sql(self) -> str:
        placeholders = ", ".join("?" for _ in _COLUMNS)
        assignments = ", ".join(f"{c}=excluded.{c}" for c in _COLUMNS if c != "id")
        return (
            f"INSERT INTO scheduled_tasks ({', '.join(_COLUMNS)}) "
            f"VALUES ({placeholders}) "
            f"ON CONFLICT(id) DO UPDATE SET {assignments}"
        )

    def upsert(self, task: Dict[str, Any]) -> None:
        values = self._encode(task)
        with self._transaction() as conn:
            conn.execute(self._upsert_sql(), tuple(values[c] for c in _COLUMNS))

    def bulk_upsert(self, tasks: List[Dict[str, Any]]) -> int:
        """Write a whole batch in one transaction (used by the JSON migration)."""
        rows = [self._encode(task) for task in tasks]
        if not rows:
            return 0
        statement = self._upsert_sql()
        with self._transaction() as conn:
            conn.executemany(
                statement, [tuple(row[c] for c in _COLUMNS) for row in rows]
            )
        return len(rows)

    def delete(self, task_id: str) -> bool:
        with self._transaction() as conn:
            cursor = conn.execute("DELETE FROM scheduled_tasks WHERE id=?", (task_id,))
            return cursor.rowcount > 0

    def has_migrated(self, source: str) -> bool:
        with _SQLITE_LOCK:
            row = self.db.get_connection().execute(
                "SELECT 1 FROM scheduler_migrations WHERE source=?", (source,)
            ).fetchone()
        return row is not None

    def mark_migrated(self, source: str, imported: int, now_ms: int) -> None:
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO scheduler_migrations (source, migrated_at, imported) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(source) DO UPDATE SET "
                "migrated_at=excluded.migrated_at, imported=excluded.imported",
                (source, now_ms, imported),
            )

    # ─── 认领层（TEC M0.4）──────────────────────────────────────────────
    # 与 autonomous_goals 同构：SQL 级 CAS 单飞认领（claim_running 0→1）。
    # 进程内的 ``SchedulerService._running`` 只能防本进程重入；SQL 认领
    # 额外覆盖"多实例 / 上次进程崩溃后认领残留"场景。

    def try_claim(self, task_id: str, lease_seconds: int = 900) -> bool:
        """SQL 级单飞认领（CAS: claim_running 0→1）。

        返回 True 表示认领成功；False 表示已被其他 worker 持有或任务不存在。
        """
        now = datetime.now(timezone.utc)  # noqa: UP017 — datetime.UTC 是 Py 3.11+, sage-backend 跑 3.10, win7 跑 3.8
        expires = now + timedelta(seconds=lease_seconds)
        with self._transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE scheduled_tasks
                SET claim_running = 1, claimed_at = ?, lease_expires_at = ?
                WHERE id = ? AND claim_running = 0
                """,
                (now.isoformat(), expires.isoformat(), task_id),
            )
            return cursor.rowcount > 0

    def release_claim(self, task_id: str) -> None:
        """释放认领（触发结束或失败时调用）。"""
        with self._transaction() as conn:
            conn.execute(
                """
                UPDATE scheduled_tasks
                SET claim_running = 0, claimed_at = NULL, lease_expires_at = NULL
                WHERE id = ?
                """,
                (task_id,),
            )

    def heartbeat_lease(self, task_id: str, lease_seconds: int = 900) -> None:
        """续约 lease。"""
        now = datetime.now(timezone.utc)  # noqa: UP017 — datetime.UTC 是 Py 3.11+, sage-backend 跑 3.10, win7 跑 3.8
        expires = now + timedelta(seconds=lease_seconds)
        with self._transaction() as conn:
            conn.execute(
                """
                UPDATE scheduled_tasks
                SET lease_expires_at = ?
                WHERE id = ? AND claim_running = 1
                """,
                (expires.isoformat(), task_id),
            )

    def is_claimed(self, task_id: str) -> bool:
        """任务当前是否被某个执行者（可能属于其它实例）持有。"""
        with _SQLITE_LOCK:
            row = self.db.get_connection().execute(
                "SELECT claim_running FROM scheduled_tasks WHERE id=?",
                (task_id,),
            ).fetchone()
        return bool(row and row["claim_running"])

    def find_expired_claims(self) -> List[str]:
        """返回 lease 过期的已认领任务 ID（崩溃恢复扫描用）。"""
        now = datetime.now(timezone.utc).isoformat()  # noqa: UP017 — datetime.UTC 是 Py 3.11+, sage-backend 跑 3.10, win7 跑 3.8
        with _SQLITE_LOCK:
            rows = self.db.get_connection().execute(
                """
                SELECT id FROM scheduled_tasks
                WHERE claim_running = 1
                  AND lease_expires_at IS NOT NULL
                  AND lease_expires_at < ?
                """,
                (now,),
            ).fetchall()
        return [row["id"] for row in rows]

    def reset_claim(self, task_id: str) -> bool:
        """崩溃恢复：释放过期认领（不改任务本身的状态字段）。"""
        with self._transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE scheduled_tasks
                SET claim_running = 0, claimed_at = NULL, lease_expires_at = NULL
                WHERE id = ? AND claim_running = 1
                """,
                (task_id,),
            )
            return cursor.rowcount > 0

    # ─── last_status 可见性（TEC v2 B2 advance-before-execute）────────────
    # 前端已支持 last_status='running' 渲染（ScheduledTasks.tsx:173 executing
    # 徽章、TaskCenterRuntimeHost.tsx:72 持续轮询）。后端在 _fire() 执行前写入，
    # 崩溃恢复时把滞留 running 行批量收口为 failed。

    def set_last_status_running(
        self, task_id: str, *, allow_disabled: bool = False
    ) -> bool:
        """advance-before-execute：把 ``last_status`` 写成 ``'running'``。

        默认仅对已启用任务生效（自动回调不会命中禁用任务）；手动触发
        （run_now）传 ``allow_disabled=True``，让运行态徽标与执行事实一致。
        返回 rowcount > 0。失败仅告警，不阻断执行。
        """
        clause = "id = ?" if allow_disabled else "id = ? AND enabled = 1"
        with self._transaction() as conn:
            cursor = conn.execute(
                f"""
                UPDATE scheduled_tasks
                SET last_status = 'running', last_error = NULL
                WHERE {clause}
                """,
                (task_id,),
            )
            return cursor.rowcount > 0

    def find_running_last_status(self) -> List[str]:
        """启动期扫描：返回所有 ``last_status='running'`` 的 task_id。

        仅用于崩溃恢复诊断日志，不修改状态。
        """
        with _SQLITE_LOCK:
            rows = self.db.get_connection().execute(
                "SELECT id FROM scheduled_tasks WHERE last_status = 'running'"
            ).fetchall()
        return [row["id"] for row in rows]

    def set_last_status_failed_for_running(self, error: str) -> int:
        """启动期恢复：把滞留 ``last_status='running'`` 的行批量回退到 ``'failed'``。

        返回影响的行数。进程崩溃时 ``_fire()`` 的 finally 未执行，``last_status``
        会滞留在 ``'running'``；下次启动由本方法收口为 ``'failed'``。
        """
        with self._transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE scheduled_tasks
                SET last_status = 'failed', last_error = ?
                WHERE last_status = 'running'
                """,
                (error,),
            )
            return cursor.rowcount if hasattr(cursor, "rowcount") else 0
