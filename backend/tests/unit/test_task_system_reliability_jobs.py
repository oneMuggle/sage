"""批次 1C：后台作业可靠性回归测试。

覆盖 v36 行为：
- 快照 ``started_at`` 为真实登记时间（不再每次轮询刷新）；
- 输出文件按字节 offset 增量读取；
- 取消先进入 ``stopping``，宽限期后强制 ``killed``；
- 重启后活跃作业对账为 ``lost`` 并出现在列表中；
- TTL 回收同步清理持久化快照。
"""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from backend.data.background_job_repository import BackgroundJobRepository
from backend.domain.job import JobKind, JobSpec, JobStatus
from backend.domain.time_utils import utc_now
from backend.services.job_registry import JobRegistry
from backend.services.task_recovery import recover_lost_background_jobs

pytestmark = pytest.mark.unit


def _registry(db: Any) -> JobRegistry:
    return JobRegistry(repository=BackgroundJobRepository(db))


def _spec(owner: str = "sess-jobs") -> JobSpec:
    return JobSpec(kind=JobKind.AGENT, label="reliability job", owner_session_id=owner)


class TestSnapshotStability:
    def test_started_at_is_registration_time(
        self, setup_test_db, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
        registry = _registry(setup_test_db)
        job_id = registry.register(_spec())

        first = registry.get(job_id)
        time.sleep(0.02)
        second = registry.get(job_id)

        assert first.started_at == second.started_at
        assert second.elapsed_ms >= first.elapsed_ms


class TestOutputOffset:
    def test_incremental_read_from_log_file(
        self, setup_test_db, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
        registry = _registry(setup_test_db)
        job_id = registry.register(_spec())

        registry.record_output(job_id, "line-1\nline-2")
        first = registry.read_output(job_id, offset=0)

        assert first["lines"] == ["line-1", "line-2"]
        assert first["next_offset"] > 0
        assert first["eof"] is True

        registry.record_output(job_id, "line-3")
        second = registry.read_output(job_id, offset=first["next_offset"])

        assert second["lines"] == ["line-3"]
        assert second["next_offset"] > first["next_offset"]
        assert second["lossy"] is False

        snapshot = registry.get(job_id)
        assert snapshot.output_offset == second["next_offset"]


class TestStoppingSemantics:
    @pytest.mark.asyncio()
    async def test_cancel_enters_stopping_then_force_kills(
        self, setup_test_db, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
        registry = _registry(setup_test_db)
        job_id = registry.register(_spec())
        task = asyncio.create_task(asyncio.sleep(30))
        registry.attach_task(job_id, task)

        assert registry.cancel(job_id, cause="teardown") is True
        stopping = registry.get(job_id)
        assert stopping.status is JobStatus.STOPPING
        assert stopping.cause == "teardown"

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        registry._force_kill(job_id)  # noqa: SLF001 — 模拟宽限期到期
        killed = registry.get(job_id)
        assert killed.status is JobStatus.KILLED
        assert killed.cause == "timeout"


class TestLostReconciliation:
    def test_stale_active_job_becomes_lost(self, setup_test_db) -> None:
        repo = BackgroundJobRepository(setup_test_db)
        now = utc_now()
        repo.upsert(
            {
                "job_id": "job-stale",
                "kind": "agent",
                "label": "stale job",
                "owner_session_id": "sess-jobs",
                "boot_id": "old-boot",
                "status": "running",
                "started_at": time.time() - 600,
                "last_progress_at": time.time() - 600,
                "progress_reason": "agent_turn",
                "output_path": None,
                "output_offset": 0,
                "output_lossy": False,
                "result_summary": None,
                "error": None,
                "cause": None,
                "notified": False,
                "updated_at": (now - timedelta(minutes=10)).isoformat(),
            }
        )
        repo.upsert(
            {
                "job_id": "job-fresh",
                "kind": "agent",
                "label": "fresh job",
                "owner_session_id": "sess-jobs",
                "boot_id": "live-boot",
                "status": "running",
                "started_at": time.time(),
                "last_progress_at": time.time(),
                "progress_reason": "agent_turn",
                "output_path": None,
                "output_offset": 0,
                "output_lossy": False,
                "result_summary": None,
                "error": None,
                "cause": None,
                "notified": False,
                "updated_at": now.isoformat(),
            }
        )

        assert recover_lost_background_jobs() == 1
        stale = repo.get("job-stale")
        fresh = repo.get("job-fresh")
        assert stale["status"] == "lost"
        assert "restarted" in (stale["error"] or "")
        assert fresh["status"] == "running"

        registry = _registry(setup_test_db)
        ids = {s.job_id: s for s in registry.list_jobs()}
        assert ids["job-stale"].status is JobStatus.LOST
        assert ids["job-fresh"].status is JobStatus.RUNNING


class TestPruneCleansPersistence:
    def test_prune_terminal_deletes_persisted_row(
        self, setup_test_db, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
        registry = _registry(setup_test_db)
        job_id = registry.register(_spec())
        registry.complete(job_id, "done")

        assert registry.prune_terminal(ttl_seconds=0) == 1
        assert registry.list_jobs() == []
        assert _row_count(setup_test_db, job_id) == 0


def _row_count(db: Any, job_id: str) -> int:
    row = db.get_connection().execute(
        "SELECT COUNT(*) AS n FROM background_jobs WHERE job_id = ?",
        (job_id,),
    ).fetchone()
    return int(row["n"])
