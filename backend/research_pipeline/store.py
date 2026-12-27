"""科研流水线状态的 SQLite 仓储。

沿用 ``research_ideation/store.py`` 的加锁事务模式（``_SQLITE_LOCK`` +
``ensure_schema`` + ``BEGIN IMMEDIATE``）。两张表：

- ``research_pipelines``：每个项目一行（当前阶段/状态/修订轮次/时间戳）
- ``research_pipeline_checkpoints``：checkpoint 历史（只追加/改状态，不删除）

``SqliteStateStore`` 与 router.py 的内存 ``StateStore`` 同构（异步 ``save``/``get``），
内部直接调用同步仓储方法（与 research_ideation router 的用法一致，py38 兼容）。
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import datetime
from typing import Optional

from backend.data.database import _SQLITE_LOCK, Database

from .models import (
    CheckpointRecord,
    CheckpointStatus,
    PipelineStage,
    PipelineState,
    PipelineStatus,
)

logger = logging.getLogger(__name__)


class PipelineStateRepository:
    """流水线状态的 SQLite 仓储。"""

    def __init__(self, db: Database):
        self.db = db

    def ensure_schema(self) -> None:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            caller_owns_transaction = conn.in_transaction
            conn.execute("""
                CREATE TABLE IF NOT EXISTS research_pipelines (
                    project_id TEXT PRIMARY KEY,
                    current_stage TEXT NOT NULL,
                    status TEXT NOT NULL,
                    revision_round INTEGER NOT NULL DEFAULT 0,
                    max_revision_rounds INTEGER NOT NULL DEFAULT 2,
                    auto_advance INTEGER NOT NULL DEFAULT 0,
                    auto_advance_streak INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            self._ensure_columns(conn)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS research_pipeline_checkpoints (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    confirmed_at TEXT,
                    user_decision TEXT,
                    note TEXT,
                    revision_round INTEGER NOT NULL DEFAULT 0
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_rp_checkpoints_project
                    ON research_pipeline_checkpoints(project_id)
            """)
            if not caller_owns_transaction:
                conn.commit()

    @staticmethod
    def _ensure_columns(conn) -> None:
        """旧库补列（幂等）：max_revision_rounds / auto_advance / auto_advance_streak。"""
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(research_pipelines)").fetchall()
        }
        additions = (
            ("max_revision_rounds", "INTEGER NOT NULL DEFAULT 2"),
            ("auto_advance", "INTEGER NOT NULL DEFAULT 0"),
            ("auto_advance_streak", "INTEGER NOT NULL DEFAULT 0"),
        )
        for name, ddl in additions:
            if name not in columns:
                conn.execute(f"ALTER TABLE research_pipelines ADD COLUMN {name} {ddl}")

    @contextmanager
    def _transaction(self):
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            if conn.in_transaction:
                raise RuntimeError(
                    "pipeline repository requires an idle database connection"
                )
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def get(self, project_id: str) -> Optional[PipelineState]:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            return self._get_with_conn(conn, project_id)

    def _get_with_conn(self, conn, project_id: str) -> Optional[PipelineState]:
        row = conn.execute(
            "SELECT * FROM research_pipelines WHERE project_id = ?",
            (project_id,),
        ).fetchone()
        if row is None:
            return None
        checkpoint_rows = conn.execute(
            """SELECT * FROM research_pipeline_checkpoints
               WHERE project_id = ?
               ORDER BY created_at, rowid""",
            (project_id,),
        ).fetchall()

        checkpoints = []
        for cp_row in checkpoint_rows:
            try:
                checkpoints.append(self._row_to_checkpoint(cp_row))
            except ValueError:
                logger.warning(
                    "忽略损坏的流水线 checkpoint 行: %s", cp_row["id"]
                )
        return PipelineState(
            project_id=row["project_id"],
            current_stage=PipelineStage(row["current_stage"]),
            status=PipelineStatus(row["status"]),
            revision_round=row["revision_round"],
            checkpoints=tuple(checkpoints),
            max_revision_rounds=row["max_revision_rounds"],
            auto_advance=bool(row["auto_advance"]),
            auto_advance_streak=row["auto_advance_streak"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def save(self, state: PipelineState) -> None:
        with self._transaction() as conn:
            self._save_with_conn(conn, state)

    def _save_with_conn(self, conn, state: PipelineState) -> None:
        conn.execute(
            """INSERT OR REPLACE INTO research_pipelines
               (project_id, current_stage, status, revision_round,
                max_revision_rounds, auto_advance, auto_advance_streak,
                created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                state.project_id,
                state.current_stage.value,
                state.status.value,
                state.revision_round,
                state.max_revision_rounds,
                int(state.auto_advance),
                state.auto_advance_streak,
                state.created_at.isoformat(),
                state.updated_at.isoformat(),
            ),
        )
        for cp in state.checkpoints:
            conn.execute(
                """INSERT OR REPLACE INTO research_pipeline_checkpoints
                   (id, project_id, stage, status, created_at,
                    confirmed_at, user_decision, note, revision_round)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    cp.id,
                    cp.project_id,
                    cp.stage.value,
                    cp.status.value,
                    cp.created_at.isoformat(),
                    cp.confirmed_at.isoformat() if cp.confirmed_at else None,
                    cp.user_decision,
                    cp.note,
                    cp.revision_round,
                ),
            )

    def mutate(self, project_id: str, mutate_fn, *, replace_checkpoints: bool = False):
        """单一 ``BEGIN IMMEDIATE`` 事务内的 read-modify-write。

        与 REST / 智能体工具并发时防止丢更新：状态在锁内重新读取，``mutate_fn``
        的返回值在同一事务内落库。``mutate_fn`` 接收 ``Optional[PipelineState]``
        （None = 未初始化），返回 ``Optional[PipelineState]``；返回 None 表示
        不落库（只读或本次无变更），此时返回读到的状态。
        ``replace_checkpoints=True`` 先删除该项目既有 checkpoint 行再写入
        （用于 reset 这类整体替换语义）。
        """
        with self._transaction() as conn:
            state = self._get_with_conn(conn, project_id)
            updated = mutate_fn(state)
            if updated is not None:
                if replace_checkpoints:
                    conn.execute(
                        "DELETE FROM research_pipeline_checkpoints WHERE project_id = ?",
                        (project_id,),
                    )
                self._save_with_conn(conn, updated)
            return updated if updated is not None else state

    @staticmethod
    def _row_to_checkpoint(row) -> CheckpointRecord:
        return CheckpointRecord(
            id=row["id"],
            project_id=row["project_id"],
            stage=PipelineStage(row["stage"]),
            status=CheckpointStatus(row["status"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            confirmed_at=(
                datetime.fromisoformat(row["confirmed_at"])
                if row["confirmed_at"]
                else None
            ),
            user_decision=row["user_decision"],
            revision_round=row["revision_round"],
            note=row["note"],
        )


class SqliteStateStore:
    """与内存 ``StateStore`` 同构的异步外观（内部同步 SQLite）。"""

    def __init__(self, repository: PipelineStateRepository):
        self.repository = repository

    async def save(self, state: PipelineState) -> PipelineState:
        self.repository.save(state)
        return state

    async def mutate(self, project_id: str, mutate_fn, **kwargs):
        """异步外观：事务内 read-modify-write（见仓储同名方法）。"""
        return self.repository.mutate(project_id, mutate_fn, **kwargs)

    async def get(self, project_id: str) -> Optional[PipelineState]:
        return self.repository.get(project_id)


__all__ = ["PipelineStateRepository", "SqliteStateStore"]
