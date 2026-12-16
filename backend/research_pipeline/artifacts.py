"""科研流水线阶段产物的 SQLite 仓储（产物链 / handoff 记录）。

沿用 ``store.py`` 的加锁事务模式。表 ``research_pipeline_artifacts``：

- ``id`` (uuid hex PK) / ``project_id`` / ``stage`` / ``kind``
- ``path``（可空：文件/目录/run_id） / ``sha256``（可空）
- ``metadata_json`` / ``created_at``（ISO-8601）

``SqliteArtifactStore`` / ``MemoryArtifactStore`` 提供与 router 消费方式一致的
异步接口；``MemoryArtifactStore`` 是测试与无持久化场景的默认实现。
"""

from __future__ import annotations

import json
import logging
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple

from backend.data.database import _SQLITE_LOCK, Database
from backend.literature.run_store import read_jsonl

logger = logging.getLogger(__name__)


class ArtifactStore(Protocol):
    """阶段产物仓库协议。"""

    async def record(
        self,
        project_id: str,
        stage: str,
        kind: str,
        path: Optional[str] = None,
        sha256: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ArtifactRecord: ...

    async def list(
        self, project_id: str, stage: Optional[str] = None
    ) -> List[ArtifactRecord]: ...


def latest_passport_dir(records: Sequence[ArtifactRecord]) -> Optional[Path]:
    """从产物记录（应已按最新在前排序）定位最新护照目录（zip 后缀剥离）。"""
    for record in records:
        if record.kind == "passport" and record.path:
            raw_path = record.path
            return Path(
                raw_path[:-4] if raw_path.lower().endswith(".zip") else raw_path
            )
    return None


async def _passport_dir(
    store: ArtifactStore, project_id: str
) -> Optional[Path]:
    """定位最新护照的目录（zip 后缀剥离）；无护照/读取失败返回 None。"""
    try:
        artifacts = await store.list(project_id, stage="literature")
    except Exception:  # noqa: BLE001 — 接地失败不得阻塞检查主流程
        logger.warning("读取产物链失败，跳过引用接地: project=%s", project_id)
        return None
    return latest_passport_dir(artifacts)


async def passport_root(
    store: ArtifactStore, project_id: str
) -> Optional[Path]:
    """最新护照所在目录（fail-open：无护照/读取失败返回 None）。"""
    return await _passport_dir(store, project_id)


async def passport_paper_keys(
    store: ArtifactStore, project_id: str
) -> Optional[List[str]]:
    """从产物链解析最新护照的文献池 paper_key 列表（失败返回 None → 跳过接地）。"""
    dir_path = await _passport_dir(store, project_id)
    if dir_path is None:
        return None
    try:
        rows = read_jsonl(dir_path / "papers.jsonl")
    except (OSError, ValueError) as exc:
        logger.warning("读取护照文献池失败，跳过引用接地: %s", exc)
        return None
    keys: List[str] = []
    for row in rows:
        if isinstance(row, dict) and row.get("paper_key"):
            keys.append(str(row["paper_key"]))
    return keys


async def passport_corpus(
    store: ArtifactStore, project_id: str
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """读取最新护照的 (papers, claims) 行；缺失/损坏返回空列表（fail-open）。

    papers.jsonl 必有（护照结构的一部分）；claims.jsonl 缺失是正常状态
    （文献流水线早期），此时 claims 返回空列表。
    """
    dir_path = await _passport_dir(store, project_id)
    if dir_path is None:
        return [], []
    try:
        papers = [
            row for row in read_jsonl(dir_path / "papers.jsonl") if isinstance(row, dict)
        ]
    except (OSError, ValueError) as exc:
        logger.warning("读取护照文献池失败，跳过接地: %s", exc)
        return [], []
    claims: List[Dict[str, Any]] = []
    claims_path = dir_path / "claims.jsonl"
    if claims_path.is_file():
        try:
            claims = [
                row for row in read_jsonl(claims_path) if isinstance(row, dict)
            ]
        except (OSError, ValueError) as exc:
            logger.warning("读取护照 claims 失败，跳过 claim 接地: %s", exc)
    return papers, claims


@dataclass(frozen=True)
class ArtifactRecord:
    id: str
    project_id: str
    stage: str
    kind: str
    path: Optional[str]
    sha256: Optional[str]
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "stage": self.stage,
            "kind": self.kind,
            "path": self.path,
            "sha256": self.sha256,
            "metadata": dict(self.metadata),
            "created_at": self.created_at,
        }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()  # noqa: UP017 — py38 兼容


class PipelineArtifactRepository:
    """阶段产物的 SQLite 仓储。"""

    def __init__(self, db: Database):
        self.db = db

    def ensure_schema(self) -> None:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            caller_owns_transaction = conn.in_transaction
            conn.execute("""
                CREATE TABLE IF NOT EXISTS research_pipeline_artifacts (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    path TEXT,
                    sha256 TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_rp_artifacts_project_stage
                    ON research_pipeline_artifacts(project_id, stage)
            """)
            if not caller_owns_transaction:
                conn.commit()

    @contextmanager
    def _transaction(self):
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            if conn.in_transaction:
                raise RuntimeError(
                    "artifact repository requires an idle database connection"
                )
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def record(
        self,
        project_id: str,
        stage: str,
        kind: str,
        path: Optional[str] = None,
        sha256: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ArtifactRecord:
        record = ArtifactRecord(
            id=uuid.uuid4().hex,
            project_id=project_id,
            stage=stage,
            kind=kind,
            path=path,
            sha256=sha256,
            metadata=dict(metadata or {}),
            created_at=_now_iso(),
        )
        with self._transaction() as conn:
            conn.execute(
                """INSERT INTO research_pipeline_artifacts
                   (id, project_id, stage, kind, path, sha256,
                    metadata_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record.id,
                    record.project_id,
                    record.stage,
                    record.kind,
                    record.path,
                    record.sha256,
                    json.dumps(record.metadata, ensure_ascii=False),
                    record.created_at,
                ),
            )
        return record

    def list(
        self, project_id: str, stage: Optional[str] = None
    ) -> List[ArtifactRecord]:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            if stage is None:
                rows = conn.execute(
                    """SELECT * FROM research_pipeline_artifacts
                       WHERE project_id = ?
                       ORDER BY created_at DESC, rowid DESC""",
                    (project_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT * FROM research_pipeline_artifacts
                       WHERE project_id = ? AND stage = ?
                       ORDER BY created_at DESC, rowid DESC""",
                    (project_id, stage),
                ).fetchall()
        return [self._row_to_record(row) for row in rows]

    @staticmethod
    def _row_to_record(row) -> ArtifactRecord:
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except ValueError:
            metadata = {}
        if not isinstance(metadata, dict):
            metadata = {}
        return ArtifactRecord(
            id=row["id"],
            project_id=row["project_id"],
            stage=row["stage"],
            kind=row["kind"],
            path=row["path"],
            sha256=row["sha256"],
            metadata=metadata,
            created_at=row["created_at"],
        )


class SqliteArtifactStore:
    """与 router 同构的异步外观（内部同步 SQLite）。"""

    def __init__(self, repository: PipelineArtifactRepository):
        self.repository = repository

    async def record(
        self,
        project_id: str,
        stage: str,
        kind: str,
        path: Optional[str] = None,
        sha256: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ArtifactRecord:
        return self.repository.record(
            project_id, stage, kind, path=path, sha256=sha256, metadata=metadata
        )

    async def list(
        self, project_id: str, stage: Optional[str] = None
    ) -> List[ArtifactRecord]:
        return self.repository.list(project_id, stage=stage)


class MemoryArtifactStore:
    """内存实现（测试与无持久化场景的默认）。"""

    def __init__(self) -> None:
        self._records: List[ArtifactRecord] = []

    async def record(
        self,
        project_id: str,
        stage: str,
        kind: str,
        path: Optional[str] = None,
        sha256: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ArtifactRecord:
        record = ArtifactRecord(
            id=uuid.uuid4().hex,
            project_id=project_id,
            stage=stage,
            kind=kind,
            path=path,
            sha256=sha256,
            metadata=dict(metadata or {}),
            created_at=_now_iso(),
        )
        self._records.append(record)
        return record

    async def list(
        self, project_id: str, stage: Optional[str] = None
    ) -> List[ArtifactRecord]:
        rows = [r for r in self._records if r.project_id == project_id]
        if stage is not None:
            rows = [r for r in rows if r.stage == stage]
        return list(reversed(rows))


__all__ = [
    "ArtifactRecord",
    "ArtifactStore",
    "MemoryArtifactStore",
    "PipelineArtifactRepository",
    "SqliteArtifactStore",
    "latest_passport_dir",
    "passport_corpus",
    "passport_paper_keys",
    "passport_root",
]
