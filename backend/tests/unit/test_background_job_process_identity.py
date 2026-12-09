"""批次 3C-J10：后台作业进程身份（pid + 内核启动令牌）回归测试。

覆盖：

- ``classify_process_fate`` 三态判定（running / reused / gone）；
- ``register(pid=)`` / ``attach_process`` 落库 pid 与启动令牌；
- ``adopt_from_row`` 重启重挂（wall 时间派生 elapsed / progress）；
- ``reconcile_adopted`` 与 ``recover_lost_background_jobs`` 三态分流；
- adopted 作业取消 / 宽限强杀只对复验存活（running）的 PID 发信号。
"""

from __future__ import annotations

import os
import signal
import time
from datetime import timedelta
from typing import Any, Dict, Optional

import pytest

from backend.data.background_job_repository import BackgroundJobRepository
from backend.domain.job import JobKind, JobSpec, JobStatus
from backend.domain.time_utils import utc_now
from backend.services import job_registry as jr_module
from backend.services.job_registry import JobRegistry
from backend.services.task_recovery import recover_lost_background_jobs
from backend.tools import subprocess_util
from backend.tools.subprocess_util import classify_process_fate

pytestmark = pytest.mark.unit


def _registry(db: Any) -> JobRegistry:
    return JobRegistry(repository=BackgroundJobRepository(db))


def _spec(owner: str = "sess-j10") -> JobSpec:
    return JobSpec(kind=JobKind.AGENT, label="process job", owner_session_id=owner)


def _row(
    job_id: str,
    *,
    pid: Optional[int],
    token: Optional[str],
    status: str = "running",
    age_seconds: float = 600,
    progress_age_seconds: float = 60,
    fresh: bool = False,
) -> Dict[str, Any]:
    """构造 ``background_jobs`` 活跃行（合成值，非生产数据）。"""
    now = time.time()
    return {
        "job_id": job_id,
        "kind": JobKind.AGENT.value,
        "label": "process job",
        "owner_session_id": "sess-j10",
        "boot_id": "old-boot",
        "status": status,
        "started_at": now - age_seconds,
        "last_progress_at": now - progress_age_seconds,
        "progress_reason": "tool_call",
        "output_path": None,
        "output_offset": 0,
        "output_lossy": False,
        "result_summary": None,
        "error": None,
        "cause": None,
        "notified": False,
        "updated_at": (
            utc_now().isoformat()
            if fresh
            else (utc_now() - timedelta(seconds=int(age_seconds))).isoformat()
        ),
        "pid": pid,
        "proc_start_token": token,
    }


class TestClassifyProcessFate:
    def test_no_pid_is_gone(self) -> None:
        assert classify_process_fate(None, "boot:1") == "gone"
        assert classify_process_fate(0, "boot:1") == "gone"

    def test_dead_process_is_gone(self) -> None:
        assert classify_process_fate(4242, "boot:1", alive_probe=lambda pid: False) == "gone"

    def test_alive_without_baseline_token_is_running(self) -> None:
        assert classify_process_fate(4242, None, alive_probe=lambda pid: True) == "running"

    def test_token_read_failure_falls_back_to_running(self) -> None:
        # 读不到当前令牌（权限等）时保守判存活，绝不误杀。
        assert (
            classify_process_fate(
                4242,
                "boot:1",
                alive_probe=lambda pid: True,
                token_reader=lambda pid: None,
            )
            == "running"
        )

    def test_matching_token_is_running(self) -> None:
        assert (
            classify_process_fate(
                4242,
                "boot:1",
                alive_probe=lambda pid: True,
                token_reader=lambda pid: "boot:1",
            )
            == "running"
        )

    def test_pid_reuse_detected(self) -> None:
        assert (
            classify_process_fate(
                4242,
                "boot:1",
                alive_probe=lambda pid: True,
                token_reader=lambda pid: "boot-new:1",
            )
            == "reused"
        )


class TestProcessIdentityPersistence:
    def test_register_with_pid_captures_token(self, setup_test_db, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
        monkeypatch.setattr(subprocess_util, "process_start_token", lambda pid: "boot-1:555")
        registry = _registry(setup_test_db)
        job_id = registry.register(_spec(), pid=4242)

        row = BackgroundJobRepository(setup_test_db).get(job_id)
        assert row["pid"] == 4242
        assert row["proc_start_token"] == "boot-1:555"
        registry.complete(job_id, "done")

    def test_attach_process_binds_later(self, setup_test_db, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
        registry = _registry(setup_test_db)
        job_id = registry.register(_spec())

        monkeypatch.setattr(subprocess_util, "process_start_token", lambda pid: "boot-2:777")
        assert registry.attach_process(job_id, 4243) is True

        row = BackgroundJobRepository(setup_test_db).get(job_id)
        assert row["pid"] == 4243
        assert row["proc_start_token"] == "boot-2:777"
        registry.complete(job_id, "done")

    def test_attach_process_rejects_terminal_job(
        self, setup_test_db, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
        registry = _registry(setup_test_db)
        job_id = registry.register(_spec())
        registry.complete(job_id, "done")

        assert registry.attach_process(job_id, 4244) is False

    def test_attach_process_unknown_job(self, setup_test_db) -> None:
        registry = _registry(setup_test_db)
        assert registry.attach_process("job-missing", 4244) is False


class TestAdoptFromRow:
    def test_adopt_restores_record_with_wall_clock(
        self, setup_test_db, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
        repo = BackgroundJobRepository(setup_test_db)
        row = _row(
            "job-adopt",
            pid=os.getpid(),
            token="boot-1:1000",
            age_seconds=300,
            progress_age_seconds=45,
        )
        row["output_path"] = str(tmp_path / "job-adopt.log")
        row["output_offset"] = 123
        repo.upsert(row)

        registry = _registry(setup_test_db)
        assert registry.adopt_from_row(repo.get("job-adopt")) is True

        snap = registry.get("job-adopt")
        assert snap is not None
        assert snap.status is JobStatus.RUNNING
        # elapsed / progress_age 由持久化 wall 时间派生（不是从 0 起算）。
        assert snap.elapsed_ms >= 300_000
        assert snap.progress_age_s is not None
        assert snap.progress_age_s >= 45
        assert snap.stalled is False  # 45s < STALL_AFTER_SECONDS

    def test_adopt_is_guard_idempotent(self, setup_test_db, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
        repo = BackgroundJobRepository(setup_test_db)
        repo.upsert(_row("job-dup", pid=4242, token="boot-1:1"))
        registry = _registry(setup_test_db)

        assert registry.adopt_from_row(repo.get("job-dup")) is True
        assert registry.adopt_from_row(repo.get("job-dup")) is False

    def test_adopt_rejects_terminal_row(self, setup_test_db) -> None:
        repo = BackgroundJobRepository(setup_test_db)
        repo.upsert(_row("job-done", pid=4242, token="boot-1:1", status="completed"))
        registry = _registry(setup_test_db)

        assert registry.adopt_from_row(repo.get("job-done")) is False
        assert registry.has_job("job-done") is False

    def test_adopt_stopping_row_without_loop_is_killed(self, setup_test_db) -> None:
        # 无运行中的事件循环 → 宽限立即到期，兜底 KILLED。
        repo = BackgroundJobRepository(setup_test_db)
        repo.upsert(_row("job-stop", pid=None, token=None, status="stopping"))
        registry = _registry(setup_test_db)

        assert registry.adopt_from_row(repo.get("job-stop")) is True
        snap = registry.get("job-stop")
        assert snap is not None
        assert snap.status is JobStatus.KILLED
        assert snap.cause == "timeout"


class TestReconcileAdopted:
    def _adopt(
        self, db: Any, job_id: str, *, status: str = "running", pid: int = 4242
    ) -> JobRegistry:
        repo = BackgroundJobRepository(db)
        repo.upsert(_row(job_id, pid=pid, token="boot-1:1", status=status))
        registry = _registry(db)
        assert registry.adopt_from_row(repo.get(job_id)) is True
        return registry

    def test_reused_marks_lost(self, setup_test_db) -> None:
        registry = self._adopt(setup_test_db, "job-reused")

        assert registry.reconcile_adopted("job-reused", "reused") is True
        snap = registry.get("job-reused")
        assert snap is not None
        assert snap.status is JobStatus.LOST
        assert snap.cause == "pid_reused"

    def test_gone_marks_lost(self, setup_test_db) -> None:
        registry = self._adopt(setup_test_db, "job-gone")

        assert registry.reconcile_adopted("job-gone", "gone") is True
        snap = registry.get("job-gone")
        assert snap is not None
        assert snap.status is JobStatus.LOST
        assert snap.cause == "process_gone"

    def test_live_record_untouched(self, setup_test_db, tmp_path, monkeypatch) -> None:
        # 本进程正常持有的作业（非 adopted）绝不被对账误杀。
        monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
        registry = _registry(setup_test_db)
        job_id = registry.register(_spec())

        assert registry.reconcile_adopted(job_id, "reused") is False
        snap = registry.get(job_id)
        assert snap is not None
        assert snap.status is JobStatus.RUNNING
        registry.complete(job_id, "done")

    def test_unknown_job_returns_false(self, setup_test_db) -> None:
        registry = _registry(setup_test_db)
        assert registry.reconcile_adopted("job-missing", "reused") is False


class TestRecoveryRouting:
    def test_live_process_row_is_adopted_not_lost(self, setup_test_db, monkeypatch) -> None:
        repo = BackgroundJobRepository(setup_test_db)
        repo.upsert(_row("job-live", pid=4242, token="boot-1:1"))
        monkeypatch.setattr(subprocess_util, "classify_process_fate", lambda pid, token: "running")
        registry = _registry(setup_test_db)

        assert recover_lost_background_jobs(registry=registry) == 0
        assert registry.has_job("job-live") is True
        assert repo.get("job-live")["status"] == "running"

    def test_reused_row_without_memory_record_marks_lost(self, setup_test_db, monkeypatch) -> None:
        repo = BackgroundJobRepository(setup_test_db)
        repo.upsert(_row("job-reused-2", pid=4242, token="boot-1:1"))
        monkeypatch.setattr(subprocess_util, "classify_process_fate", lambda pid, token: "reused")
        registry = _registry(setup_test_db)

        assert recover_lost_background_jobs(registry=registry) == 1
        row = repo.get("job-reused-2")
        assert row["status"] == "lost"
        assert "reused" in (row["error"] or "")

    def test_adopted_row_reconciled_on_second_scan(self, setup_test_db, monkeypatch) -> None:
        repo = BackgroundJobRepository(setup_test_db)
        repo.upsert(_row("job-later", pid=4242, token="boot-1:1"))
        monkeypatch.setattr(subprocess_util, "classify_process_fate", lambda pid, token: "running")
        registry = _registry(setup_test_db)
        assert recover_lost_background_jobs(registry=registry) == 0
        assert registry.has_job("job-later") is True

        # 进程随后消失/被复用：第二次巡检结算 + 行级终态。
        monkeypatch.setattr(subprocess_util, "classify_process_fate", lambda pid, token: "gone")
        assert recover_lost_background_jobs(registry=registry) == 1
        snap = registry.get("job-later")
        assert snap is not None
        assert snap.status is JobStatus.LOST
        assert repo.get("job-later")["status"] == "lost"

    def test_row_without_pid_keeps_v36_behavior(self, setup_test_db) -> None:
        repo = BackgroundJobRepository(setup_test_db)
        repo.upsert(_row("job-nopid", pid=None, token=None))
        registry = _registry(setup_test_db)

        assert recover_lost_background_jobs(registry=registry) == 1
        row = repo.get("job-nopid")
        assert row["status"] == "lost"
        assert "restarted" in (row["error"] or "")

    def test_fresh_row_skipped_even_if_process_gone(self, setup_test_db, monkeypatch) -> None:
        # 多实例保护：行仍新鲜（另一存活实例在推进）时不得触碰。
        repo = BackgroundJobRepository(setup_test_db)
        repo.upsert(_row("job-fresh-3c", pid=4242, token="boot-1:1", fresh=True))
        monkeypatch.setattr(subprocess_util, "classify_process_fate", lambda pid, token: "gone")
        registry = _registry(setup_test_db)

        assert recover_lost_background_jobs(registry=registry) == 0
        assert repo.get("job-fresh-3c")["status"] == "running"


class TestAdoptedCancelSignals:
    def _adopt(self, db: Any, job_id: str, *, pid: int = 4242) -> JobRegistry:
        repo = BackgroundJobRepository(db)
        repo.upsert(_row(job_id, pid=pid, token="boot-1:1"))
        registry = _registry(db)
        assert registry.adopt_from_row(repo.get(job_id)) is True
        return registry

    def test_cancel_signals_verified_alive_process(self, setup_test_db, monkeypatch) -> None:
        registry = self._adopt(setup_test_db, "job-sig")
        monkeypatch.setattr(subprocess_util, "classify_process_fate", lambda pid, token: "running")
        sent = []
        monkeypatch.setattr(jr_module.os, "kill", lambda pid, sig: sent.append((pid, sig)))

        assert registry.cancel("job-sig") is True

        # 先 TERM；无事件循环 → 宽限立即到期 → 复验后 KILL + KILLED。
        assert (4242, signal.SIGTERM) in sent
        kill_sig = getattr(signal, "SIGKILL", signal.SIGTERM)
        assert (4242, kill_sig) in sent
        snap = registry.get("job-sig")
        assert snap is not None
        assert snap.status is JobStatus.KILLED
        assert snap.cause == "timeout"

    def test_cancel_never_signals_reused_pid(self, setup_test_db, monkeypatch) -> None:
        registry = self._adopt(setup_test_db, "job-reused-sig")
        monkeypatch.setattr(subprocess_util, "classify_process_fate", lambda pid, token: "reused")
        sent = []
        monkeypatch.setattr(jr_module.os, "kill", lambda pid, sig: sent.append((pid, sig)))

        assert registry.cancel("job-reused-sig") is True
        assert sent == []  # 复用 PID 绝不触碰
        snap = registry.get("job-reused-sig")
        assert snap is not None
        assert snap.status is JobStatus.KILLED

    def test_signal_process_requires_pid(self, setup_test_db, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("SAGE_USER_DATA_DIR", str(tmp_path))
        registry = _registry(setup_test_db)
        job_id = registry.register(_spec())

        assert registry._signal_process(job_id, force=False) is False  # noqa: SLF001
        registry.complete(job_id, "done")
