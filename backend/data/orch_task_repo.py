"""``OrchTaskRepository`` — 编排 task 状态持久化（Wave 2 P1-4）。

与 ``OrchRunRepository`` 同模式（``self.db = get_database()``）。orch_tasks
表存每个 task 的实时状态（status / retry_count / blocked_by / scratch_dir），
由 ChatDispatcher 每次 ``_emit_task_status`` 时 upsert 覆盖。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, List, Optional, Sequence

from backend.data.database import get_database


@dataclass
class OrchTask:
    task_id: str
    run_id: str
    agent_id: str
    goal: str
    status: str = "queued"  # queued|running|done|failed
    retry_count: int = 0
    revision: int = 0
    error: Optional[str] = None
    output_preview: Optional[str] = None
    blocked_by: Optional[List[str]] = None
    scratch_dir: Optional[str] = None
    started_at: Optional[int] = None
    finished_at: Optional[int] = None
    # RT24 (round32): 任务级用量/时长 —— 终态落库（dispatcher 写入）。
    used_tokens: Optional[int] = None
    duration_ms: Optional[int] = None
    # M4.3b (2026-11-23): 金额不在本表 —— 以 usage_events 为唯一真相源
    # （backend/data/usage_cost_repo.py 按 run_id 聚合）。2026-11-24 起主键
    # 改为 (run_id, task_id) 后跨 run 行已隔离，金额仍留在账本层，避免与
    # 计费口径（含未定价模型）在两张表间漂移。
    parent_task_id: Optional[str] = None
    depth: int = 0
    # RT26 (round49): 重派来源任务 ID —— 历史任务树"重派"徽章。
    retry_of: Optional[str] = None
    # P2-T (2026-12-16): write-ahead claim + 有界自动续跑账本列。
    claim_owner: Optional[str] = None
    claimed_at: Optional[int] = None
    claim_expires_at: Optional[int] = None
    resume_attempts: int = 0


class OrchTaskRepository:
    """SQLite-backed orch_tasks CRUD。"""

    def __init__(self) -> None:
        self.db = get_database()

    def upsert_state(
        self,
        task_id: str,
        run_id: str,
        agent_id: str,
        goal: str,
        status: str,
        retry_count: int = 0,
        error: Optional[str] = None,
        output_preview: Optional[str] = None,
        blocked_by: Optional[List[str]] = None,
        scratch_dir: Optional[str] = None,
        started_at: Optional[int] = None,
        finished_at: Optional[int] = None,
        used_tokens: Optional[int] = None,
        duration_ms: Optional[int] = None,
        parent_task_id: Optional[str] = None,
        depth: int = 0,
        retry_of: Optional[str] = None,
    ) -> None:
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO orch_tasks (
                task_id, run_id, agent_id, goal, status, retry_count,
                error, output_preview, blocked_by, scratch_dir,
                started_at, finished_at, used_tokens, duration_ms,
                parent_task_id, depth, retry_of
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, task_id) DO UPDATE SET
                status=excluded.status,
                retry_count=excluded.retry_count,
                error=excluded.error,
                output_preview=excluded.output_preview,
                started_at=excluded.started_at,
                finished_at=excluded.finished_at,
                used_tokens=excluded.used_tokens,
                duration_ms=excluded.duration_ms,
                parent_task_id=excluded.parent_task_id,
                depth=excluded.depth,
                retry_of=excluded.retry_of
                -- revision is intentionally NOT touched here: it is an
                -- append-only audit counter bumped only by
                -- ``bump_revision_for_steer`` after a successful steer INSERT.
            """,
            (
                task_id,
                run_id,
                agent_id,
                goal,
                status,
                retry_count,
                error,
                output_preview,
                json.dumps(blocked_by) if blocked_by is not None else None,
                scratch_dir,
                started_at,
                finished_at,
                used_tokens,
                duration_ms,
                parent_task_id,
                depth,
                retry_of,
            ),
        )
        conn.commit()

    def mark_failed(
        self, run_id: str, task_id: str, error: Optional[str] = None
    ) -> bool:
        """把未完成任务置 failed（启动期孤儿对账；不覆盖已完成）。

        C3（2026-12-05）：lane_recovery 标记孤儿 lane 后同步任务行，
        使 interrupted run 能被 rerun-failed 识别续跑。
        """
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE orch_tasks SET status = 'failed', error = ?, finished_at = ? "
            "WHERE run_id = ? AND task_id = ? AND status != 'done'",
            (error, int(time.time() * 1000), run_id, task_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def get(self, run_id: str, task_id: str) -> Optional[OrchTask]:
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM orch_tasks WHERE run_id = ? AND task_id = ?",
            (run_id, task_id),
        )
        row = cursor.fetchone()
        return self._row_to_task(row) if row else None

    def list_by_run(self, run_id: str) -> List[OrchTask]:
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM orch_tasks WHERE run_id = ? ORDER BY task_id ASC",
            (run_id,),
        )
        return [self._row_to_task(row) for row in cursor.fetchall()]

    def list_by_runs(self, run_ids: Sequence[str]) -> List[OrchTask]:
        """M4.2 (2026-11-23): 批量取多个 run 的子任务（canonical run 目录用）。

        逐 run 调 ``list_by_run`` 会产生 N 次查询；目录端点一次最多覆盖
        几十个 run，批量写法避免 N+1。``run_ids`` 来自内部查询结果（非用户
        输入）；空集合直接返回空列表。
        """
        if not run_ids:
            return []
        placeholders = ",".join("?" for _ in run_ids)
        conn = self.db.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM orch_tasks WHERE run_id IN ("
            + placeholders
            + ") ORDER BY run_id ASC, task_id ASC",
            tuple(run_ids),
        )
        return [self._row_to_task(row) for row in cursor.fetchall()]

    def _row_to_task(self, row: Any) -> OrchTask:
        blocked_by = json.loads(row["blocked_by"]) if row["blocked_by"] else None
        # RT24: 旧库可能尚未迁移出新列（init_db 前置保证一般已迁移，防御）。
        _cols = set(row.keys())
        return OrchTask(
            task_id=row["task_id"],
            run_id=row["run_id"],
            agent_id=row["agent_id"],
            goal=row["goal"],
            status=row["status"],
            retry_count=row["retry_count"],
            revision=row["revision"] if "revision" in _cols else 0,
            error=row["error"],
            output_preview=row["output_preview"],
            blocked_by=blocked_by,
            scratch_dir=row["scratch_dir"],
            used_tokens=row["used_tokens"] if "used_tokens" in _cols else None,
            duration_ms=row["duration_ms"] if "duration_ms" in _cols else None,
            parent_task_id=row["parent_task_id"] if "parent_task_id" in _cols else None,
            depth=row["depth"] if "depth" in _cols else 0,
            retry_of=row["retry_of"] if "retry_of" in _cols else None,
            claim_owner=row["claim_owner"] if "claim_owner" in _cols else None,
            claimed_at=row["claimed_at"] if "claimed_at" in _cols else None,
            claim_expires_at=(
                row["claim_expires_at"] if "claim_expires_at" in _cols else None
            ),
            resume_attempts=(
                row["resume_attempts"] if "resume_attempts" in _cols else 0
            ),
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    # ------------------------------------------------------------------ CAS

    def claim_task(
        self,
        run_id: str,
        task_id: str,
        owner: str,
        lease_ms: int = 1_800_000,
        now_ms: Optional[int] = None,
    ) -> bool:
        """write-ahead claim：执行前写入执行者与租约（CAS）。

        - 仅非终态任务可 claim；
        - 无 claim / 同 owner 重入 / 租约过期 → 可写入；
        - 其他 owner 持有活跃 claim → False；
        - 任务行不存在（部分测试/降级路径）→ True fail-open（不阻断执行）。
        """
        now = int(time.time() * 1000) if now_ms is None else int(now_ms)
        expires = now + int(lease_ms)
        conn = self.db.get_connection()
        cursor = conn.execute(
            """
            UPDATE orch_tasks
            SET claim_owner = ?, claimed_at = ?, claim_expires_at = ?
            WHERE run_id = ? AND task_id = ?
              AND status NOT IN ('done', 'failed', 'cancelled', 'skipped')
              AND (
                claim_owner IS NULL
                OR claim_owner = ?
                OR claim_expires_at IS NULL
                OR claim_expires_at < ?
              )
            """,
            (owner, now, expires, run_id, task_id, owner, now),
        )
        conn.commit()
        if cursor.rowcount > 0:
            return True
        row = conn.execute(
            "SELECT 1 FROM orch_tasks WHERE run_id = ? AND task_id = ?",
            (run_id, task_id),
        ).fetchone()
        return row is None

    def release_claim(
        self, run_id: str, task_id: str, owner: Optional[str] = None
    ) -> bool:
        """释放 claim（仅清理匹配 owner 的 claim；owner=None 无条件清理）。"""
        conn = self.db.get_connection()
        if owner is None:
            cursor = conn.execute(
                "UPDATE orch_tasks SET claim_owner = NULL, claimed_at = NULL, "
                "claim_expires_at = NULL WHERE run_id = ? AND task_id = ?",
                (run_id, task_id),
            )
        else:
            cursor = conn.execute(
                "UPDATE orch_tasks SET claim_owner = NULL, claimed_at = NULL, "
                "claim_expires_at = NULL WHERE run_id = ? AND task_id = ? "
                "AND claim_owner = ?",
                (run_id, task_id, owner),
            )
        conn.commit()
        return cursor.rowcount > 0

    def try_claim_auto_resume(
        self,
        run_id: str,
        task_id: str,
        owner: str,
        max_attempts: int,
        lease_ms: int = 1_800_000,
        now_ms: Optional[int] = None,
        force: bool = False,
    ) -> Optional[int]:
        """有界自动续跑 CAS：write-ahead 递增 resume_attempts 并回到 pending。

        先记账再续跑（续跑途中再次崩溃仍消耗次数）。返回新的尝试次数；
        - 任务不存在 / done / 已达 ``max_attempts`` / 非 force 且存在活跃
          claim → None（不授予）。
        - ``force=True``：启动期 leader 对账孤儿 lane 时抢占已死执行者的
          claim（孤儿 lane 心跳已超时）。
        """
        limit = int(max_attempts)
        if limit <= 0:
            return None
        now = int(time.time() * 1000) if now_ms is None else int(now_ms)
        expires = now + int(lease_ms)
        conn = self.db.get_connection()
        sql = (
            "UPDATE orch_tasks SET resume_attempts = resume_attempts + 1, "
            "status = 'pending', error = NULL, finished_at = NULL, "
            "claim_owner = ?, claimed_at = ?, claim_expires_at = ? "
            "WHERE run_id = ? AND task_id = ? AND status != 'done' "
            "AND resume_attempts < ? "
        )
        params = [owner, now, expires, run_id, task_id, limit]
        if not force:
            sql += (
                "AND (claim_owner IS NULL OR claim_expires_at IS NULL "
                "OR claim_expires_at < ?)"
            )
            params.append(now)
        cursor = conn.execute(sql, tuple(params))
        conn.commit()
        if cursor.rowcount <= 0:
            return None
        row = conn.execute(
            "SELECT resume_attempts FROM orch_tasks WHERE run_id = ? AND task_id = ?",
            (run_id, task_id),
        ).fetchone()
        return int(row["resume_attempts"]) if row is not None else None

    def bump_revision_for_steer(self, run_id: str, task_id: str) -> bool:
        """Bump ``revision`` unconditionally after a successful steer INSERT.

        This makes the DB ``revision`` column an observable audit trail of
        successful steers. It is **not** the CAS authority — the in-memory
        ``SnapshotStore`` task revision is. The two counters count different
        things:
          - ``SnapshotStore.revision``: every task event (created/started/progress/...)
          - ``orch_tasks.revision``: successful steer count only

        Returns True iff a row was updated (task existed in the DB).
        """
        conn = self.db.get_connection()
        cursor = conn.execute(
            "UPDATE orch_tasks SET revision = revision + 1"
            " WHERE run_id = ? AND task_id = ?",
            (run_id, task_id),
        )
        conn.commit()
        return cursor.rowcount > 0
