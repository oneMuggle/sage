"""reset-boundary 账本的持久化：SQLite 仓储 + 异步外观 + 内存实现。

表 ``research_pipeline_reset_boundaries``（PK ``project_id, seq``）只追加，
条目以 canonical JSON 存于 ``entry_json``；``kind`` / ``hash`` /
``consumes_hash`` 冗余成列便于查询。

``consume`` 的账本合并语义（对齐 ARS 护照恢复）：

- 本地账本为空 → 整份收养护照内嵌账本（seed），再追加 resume 条目；
- 本地账本非空 → 要求 seed 是本地账本的逐条 canonical 前缀，
  否则视为分叉（``LedgerError``）；
- resume 追加本身经 ``append_resume_entry`` 校验（双续接/未知边界拒绝）。

事务沿用 ``store.py`` 的 ``_SQLITE_LOCK`` + ``BEGIN IMMEDIATE`` 模式。
"""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone  # noqa: UP017 - Py3.8 win7 LTS
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from backend.data.database import _SQLITE_LOCK, Database

from .passport_ledger import (
    LedgerError,
    append_boundary_entry,
    append_resume_entry,
    canonical_json_bytes,
    verify_ledger,
)

logger = logging.getLogger(__name__)

TABLE_NAME = "research_pipeline_reset_boundaries"


def _entry_json(entry: Mapping[str, Any]) -> str:
    return canonical_json_bytes(dict(entry)).decode("utf-8")


def _created_at_for(entry: Mapping[str, Any]) -> str:
    generated = entry.get("generated_at")
    if isinstance(generated, str) and generated:
        return generated
    return datetime.now(timezone.utc).isoformat()  # noqa: UP017


def merge_seed_entries(
    local_entries: Sequence[Mapping[str, Any]],
    seed_entries: Sequence[Mapping[str, Any]],
    project_id: str,
) -> Tuple[Dict[str, Any], ...]:
    """把护照内嵌账本（seed）与本地账本合并，返回合并后的账本元组。

    Raises
    ------
    LedgerError
        seed 为空、校验失败、项目不符，或与本地账本分叉。
    """
    seed = tuple(dict(entry) for entry in seed_entries)
    if not seed:
        raise LedgerError("护照账本为空")
    issues = verify_ledger(seed)
    if issues:
        raise LedgerError("护照账本校验失败: " + "; ".join(issues))
    mismatched_project = [
        entry.get("project_id")
        for entry in seed
        if entry.get("project_id") != project_id
    ]
    if mismatched_project:
        raise LedgerError(
            f"护照账本属于项目 {mismatched_project[0]}，与目标项目 {project_id} 不符"
        )
    local = tuple(dict(entry) for entry in local_entries)
    if not local:
        return seed
    if len(seed) > len(local):
        raise LedgerError("本地账本较短且非护照账本前缀，疑似分叉")
    for index, seed_entry in enumerate(seed):
        if canonical_json_bytes(seed_entry) != canonical_json_bytes(local[index]):
            raise LedgerError(f"账本第 {index} 条与护照不一致，疑似分叉")
    return local


def _consume(
    local_entries: Sequence[Mapping[str, Any]],
    seed_entries: Sequence[Mapping[str, Any]],
    project_id: str,
    boundary_hash: str,
    resume_fields: Mapping[str, Any],
) -> Tuple[Dict[str, Any], ...]:
    fields = dict(resume_fields)
    if fields.get("consumes_hash") != boundary_hash:
        raise LedgerError("resume 字段 consumes_hash 与目标边界不一致")
    if fields.get("project_id") != project_id:
        raise LedgerError("resume 字段 project_id 与目标项目不一致")
    merged = merge_seed_entries(local_entries, seed_entries, project_id)
    return append_resume_entry(merged, **fields)


class ResetBoundaryRepository:
    """reset-boundary 账本的 SQLite 仓储。"""

    def __init__(self, db: Database):
        self.db = db

    def ensure_schema(self) -> None:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            caller_owns_transaction = conn.in_transaction
            conn.execute(f"""
                CREATE TABLE IF NOT EXISTS {TABLE_NAME} (
                    project_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    hash TEXT,
                    consumes_hash TEXT,
                    entry_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, seq)
                )
            """)
            if not caller_owns_transaction:
                conn.commit()

    @contextmanager
    def _transaction(self):
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            if conn.in_transaction:
                raise RuntimeError(
                    "reset boundary repository requires an idle database "
                    "connection"
                )
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def list_entries(self, project_id: str) -> List[Dict[str, Any]]:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            rows = conn.execute(
                f"""SELECT entry_json FROM {TABLE_NAME}
                    WHERE project_id = ?
                    ORDER BY seq""",
                (project_id,),
            ).fetchall()
        entries: List[Dict[str, Any]] = []
        for row in rows:
            try:
                entries.append(json.loads(row["entry_json"]))
            except ValueError:
                logger.warning(
                    "忽略损坏的 reset boundary 行: project=%s", project_id
                )
        return entries

    def append_boundary(
        self, project_id: str, fields: Mapping[str, Any]
    ) -> Tuple[Dict[str, Any], int]:
        """在校验链上追加一条边界条目。返回 (条目, seq)。"""
        with self._transaction() as conn:
            entries = self._list_entries_locked(conn, project_id)
            updated = append_boundary_entry(entries, dict(fields))
            entry = dict(updated[-1])
            seq = len(entries)
            self._insert_entry(conn, project_id, entry, seq)
        return entry, seq

    def consume(
        self,
        project_id: str,
        seed_entries: Sequence[Mapping[str, Any]],
        boundary_hash: str,
        resume_fields: Mapping[str, Any],
    ) -> Tuple[Dict[str, Any], int]:
        """消费边界：合并 seed 账本并追加 resume 条目。返回 (条目, seq)。"""
        with self._transaction() as conn:
            entries = self._list_entries_locked(conn, project_id)
            if not entries:
                # 空库收养护照账本：逐条写入 seed 后再追加 resume。
                merged = merge_seed_entries((), seed_entries, project_id)
                for index, seed_entry in enumerate(merged):
                    self._insert_entry(
                        conn, project_id, dict(seed_entry), index
                    )
            updated = _consume(
                entries, seed_entries, project_id, boundary_hash,
                resume_fields,
            )
            entry = dict(updated[-1])
            seq = len(updated) - 1
            self._insert_entry(conn, project_id, entry, seq)
        return entry, seq

    def _list_entries_locked(
        self, conn, project_id: str
    ) -> List[Dict[str, Any]]:
        rows = conn.execute(
            f"""SELECT entry_json FROM {TABLE_NAME}
                WHERE project_id = ?
                ORDER BY seq""",
            (project_id,),
        ).fetchall()
        entries: List[Dict[str, Any]] = []
        for row in rows:
            try:
                entries.append(json.loads(row["entry_json"]))
            except ValueError as exc:
                raise LedgerError(
                    f"账本行损坏无法解析: {exc}"
                ) from exc
        return entries

    @staticmethod
    def _insert_entry(
        conn, project_id: str, entry: Mapping[str, Any], seq: int
    ) -> None:
        conn.execute(
            f"""INSERT INTO {TABLE_NAME}
               (project_id, seq, kind, hash, consumes_hash,
                entry_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                project_id,
                seq,
                entry.get("kind"),
                entry.get("hash"),
                entry.get("consumes_hash"),
                _entry_json(entry),
                _created_at_for(entry),
            ),
        )


class SqliteResetBoundaryStore:
    """与内存 ``MemoryResetBoundaryStore`` 同构的异步外观。"""

    def __init__(self, repository: ResetBoundaryRepository):
        self.repository = repository

    async def list_entries(self, project_id: str) -> List[Dict[str, Any]]:
        return self.repository.list_entries(project_id)

    async def append_boundary(
        self, project_id: str, fields: Mapping[str, Any]
    ) -> Tuple[Dict[str, Any], int]:
        return self.repository.append_boundary(project_id, fields)

    async def consume(
        self,
        project_id: str,
        seed_entries: Sequence[Mapping[str, Any]],
        boundary_hash: str,
        resume_fields: Mapping[str, Any],
    ) -> Tuple[Dict[str, Any], int]:
        return self.repository.consume(
            project_id, seed_entries, boundary_hash, resume_fields
        )


class MemoryResetBoundaryStore:
    """进程内账本（测试/无库场景），语义与 SQLite 实现一致。"""

    def __init__(self) -> None:
        self._entries: Dict[str, List[Dict[str, Any]]] = {}

    async def list_entries(self, project_id: str) -> List[Dict[str, Any]]:
        return [dict(entry) for entry in self._entries.get(project_id, [])]

    async def append_boundary(
        self, project_id: str, fields: Mapping[str, Any]
    ) -> Tuple[Dict[str, Any], int]:
        updated = append_boundary_entry(
            tuple(self._entries.get(project_id, ())), dict(fields)
        )
        self._entries[project_id] = [dict(entry) for entry in updated]
        return dict(updated[-1]), len(updated) - 1

    async def consume(
        self,
        project_id: str,
        seed_entries: Sequence[Mapping[str, Any]],
        boundary_hash: str,
        resume_fields: Mapping[str, Any],
    ) -> Tuple[Dict[str, Any], int]:
        updated = _consume(
            tuple(self._entries.get(project_id, ())),
            seed_entries,
            project_id,
            boundary_hash,
            resume_fields,
        )
        self._entries[project_id] = [dict(entry) for entry in updated]
        return dict(updated[-1]), len(updated) - 1


__all__ = [
    "TABLE_NAME",
    "MemoryResetBoundaryStore",
    "ResetBoundaryRepository",
    "SqliteResetBoundaryStore",
    "merge_seed_entries",
]
