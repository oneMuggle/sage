"""JobRegistry 后台作业抽象层单元测试。

覆盖：
- 登记 / 查询 / 快照
- owner 并发上限与 owner 隔离
- 终态流转（complete / fail / kill / cancel）
- asyncio 任务取消请求
- owner 生命周期终结（``on_owner_disposed``）
- 单例 get / reset
"""

from __future__ import annotations

import asyncio
from typing import Optional

import pytest

from backend.domain.job import JobKind, JobSnapshot, JobSpec, JobStatus
from backend.services.job_registry import (
    MAX_OUTPUT_LINE_CHARS,
    OUTPUT_RING_LINES,
    STALL_AFTER_SECONDS,
    JobRegistry,
    get_job_registry,
    reset_job_registry,
)


def _spec(
    owner: str = "sess-1",
    kind: JobKind = JobKind.AGENT,
    label: str = "job",
) -> JobSpec:
    return JobSpec(kind=kind, label=label, owner_session_id=owner)


class TestRegistration:
    def test_register_returns_job_id_and_snapshot_is_running(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())

        assert job_id.startswith("job-")
        snapshot = registry.get(job_id)
        assert snapshot is not None
        assert snapshot.status is JobStatus.RUNNING
        assert snapshot.kind is JobKind.AGENT
        assert snapshot.owner_session_id == "sess-1"
        assert snapshot.label == "job"

    def test_status_of_unknown_job_is_none(self):
        registry = JobRegistry()
        assert registry.status_of("job-nope") is None
        assert registry.get("job-nope") is None

    def test_register_keeps_metadata_and_kind(self):
        registry = JobRegistry()
        job_id = registry.register(
            JobSpec(
                kind=JobKind.OFF_PEAK,
                label="nightly",
                owner_session_id="sess-9",
                metadata={"handle_id": "h1"},
            )
        )
        snapshot = registry.get(job_id)
        assert snapshot.kind is JobKind.OFF_PEAK
        assert snapshot.owner_session_id == "sess-9"

    def test_snapshot_to_dict_shape(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())
        data = registry.get(job_id).to_dict()

        assert set(data) == {
            "job_id",
            "kind",
            "label",
            "owner_session_id",
            "status",
            "started_at",
            "elapsed_ms",
            "result_summary",
            "progress_age_s",
            "stalled",
            "stall_reason",
            "cause",
            "output_offset",
            "output_lossy",
        }
        assert data["kind"] == "agent"
        assert data["status"] == "running"
        assert isinstance(data["elapsed_ms"], int)
        assert data["result_summary"] is None
        assert data["stalled"] is False
        assert isinstance(data["progress_age_s"], float)
        # started_at 为 ISO-8601 字符串
        assert "T" in data["started_at"]


class TestOwnerConcurrency:
    def test_owner_concurrency_limit_raises(self):
        registry = JobRegistry(max_concurrent_per_owner=2)
        registry.register(_spec(owner="sess-1"))
        registry.register(_spec(owner="sess-1"))

        with pytest.raises(RuntimeError, match="owner_concurrency_limit"):
            registry.register(_spec(owner="sess-1"))

    def test_other_owner_not_blocked_by_limit(self):
        registry = JobRegistry(max_concurrent_per_owner=1)
        registry.register(_spec(owner="sess-1"))

        # sess-2 有独立配额
        job_id = registry.register(_spec(owner="sess-2"))
        assert registry.get(job_id) is not None

    def test_terminal_job_frees_owner_slot(self):
        registry = JobRegistry(max_concurrent_per_owner=1)
        first = registry.register(_spec(owner="sess-1"))
        registry.complete(first)

        second = registry.register(_spec(owner="sess-1"))
        assert registry.status_of(second) is JobStatus.RUNNING

    def test_default_limit_is_four(self):
        assert JobRegistry.MAX_CONCURRENT_PER_OWNER == 4


class TestStateTransitions:
    def test_complete_sets_terminal_status(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())
        registry.complete(job_id, summary="done")

        snapshot = registry.get(job_id)
        assert snapshot.status is JobStatus.COMPLETED
        assert snapshot.result_summary == "done"
        assert snapshot.status.is_terminal is True

    def test_fail_sets_failed_status(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())
        registry.fail(job_id, summary="boom")

        assert registry.status_of(job_id) is JobStatus.FAILED

    def test_kill_marks_killed(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())
        assert registry.kill(job_id) is True

        assert registry.status_of(job_id) is JobStatus.KILLED

    def test_kill_on_terminal_job_returns_false(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())
        registry.complete(job_id)

        assert registry.kill(job_id) is False
        assert registry.status_of(job_id) is JobStatus.COMPLETED

    def test_terminal_state_is_not_overwritten(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())
        registry.complete(job_id, summary="first")
        registry.fail(job_id, summary="second")

        snapshot = registry.get(job_id)
        assert snapshot.status is JobStatus.COMPLETED
        assert snapshot.result_summary == "first"

    def test_cancel_marks_killed(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())

        assert registry.cancel(job_id) is True
        assert registry.status_of(job_id) is JobStatus.KILLED

    def test_cancel_unknown_job_returns_false(self):
        registry = JobRegistry()
        assert registry.cancel("job-nope") is False

    def test_cancel_terminal_job_returns_false(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())
        registry.complete(job_id)

        assert registry.cancel(job_id) is False


class TestListJobs:
    def test_list_jobs_filters_by_owner(self):
        registry = JobRegistry()
        a = registry.register(_spec(owner="sess-1"))
        b = registry.register(_spec(owner="sess-2"))

        owners = [s.owner_session_id for s in registry.list_jobs(owner="sess-1")]
        assert owners == ["sess-1"]
        assert a != b

    def test_list_jobs_without_owner_returns_all(self):
        registry = JobRegistry()
        registry.register(_spec(owner="sess-1"))
        registry.register(_spec(owner="sess-2"))

        assert len(registry.list_jobs()) == 2

    def test_list_jobs_unknown_owner_is_empty(self):
        registry = JobRegistry()
        assert registry.list_jobs(owner="sess-nope") == []


class TestOwnerDisposal:
    def test_dispose_kills_only_target_owner_jobs(self):
        registry = JobRegistry()
        registry.register(_spec(owner="sess-1"))
        registry.register(_spec(owner="sess-2"))

        killed = registry.on_owner_disposed("sess-1")

        assert killed == 1
        assert registry.status_of(registry.list_jobs(owner="sess-1")[0].job_id) is (
            JobStatus.KILLED
        )
        assert registry.status_of(registry.list_jobs(owner="sess-2")[0].job_id) is (
            JobStatus.RUNNING
        )

    def test_dispose_returns_zero_when_no_jobs(self):
        registry = JobRegistry()
        assert registry.on_owner_disposed("sess-nope") == 0

    def test_dispose_ignores_already_terminal_jobs(self):
        registry = JobRegistry()
        job_id = registry.register(_spec(owner="sess-1"))
        registry.complete(job_id)

        assert registry.on_owner_disposed("sess-1") == 0


class TestTaskCancellation:
    @pytest.mark.asyncio()
    async def test_cancel_requests_task_cancellation(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())

        started = asyncio.Event()

        async def _forever() -> None:
            started.set()
            await asyncio.sleep(3600)

        task = asyncio.create_task(_forever())
        registry.attach_task(job_id, task)
        await started.wait()

        assert registry.cancel(job_id) is True
        with pytest.raises(asyncio.CancelledError):
            await task

    @pytest.mark.asyncio()
    async def test_cancel_from_other_thread_uses_call_soon_threadsafe(self):
        """会话删除端点是同步路由（跑在线程池），取消必须跨线程安全。"""
        import threading

        registry = JobRegistry()
        job_id = registry.register(_spec())

        started = asyncio.Event()

        async def _forever() -> None:
            started.set()
            await asyncio.sleep(3600)

        task = asyncio.create_task(_forever())
        registry.attach_task(job_id, task)
        await started.wait()

        result: dict = {}

        def _from_thread() -> None:
            result["ok"] = registry.cancel(job_id)

        thread = threading.Thread(target=_from_thread)
        thread.start()
        thread.join(timeout=5)

        assert result.get("ok") is True
        assert registry.status_of(job_id) is JobStatus.KILLED
        with pytest.raises(asyncio.CancelledError):
            await task


class TestSingleton:
    def test_get_job_registry_is_singleton(self):
        reset_job_registry()
        try:
            first = get_job_registry()
            second = get_job_registry()
            assert first is second
        finally:
            reset_job_registry()

    def test_reset_job_registry_creates_new_instance(self):
        reset_job_registry()
        first = get_job_registry()
        reset_job_registry()
        second = get_job_registry()
        assert first is not second
        reset_job_registry()


class TestSnapshotType:
    def test_snapshot_is_job_snapshot_instance(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())
        snapshot: Optional[JobSnapshot] = registry.get(job_id)
        assert isinstance(snapshot, JobSnapshot)

    def test_job_status_terminal_set(self):
        assert JobStatus.COMPLETED.is_terminal
        assert JobStatus.FAILED.is_terminal
        assert JobStatus.KILLED.is_terminal
        assert JobStatus.RUNNING.is_terminal is False
        assert JobStatus.PENDING.is_terminal is False


class TestOutputRingAndStall:
    """Phase 2 批次 2c：输出环与进度式卡死检测。"""

    def test_record_output_keeps_latest_lines_only(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())

        registry.record_output(job_id, "\n".join(f"line-{i}" for i in range(60)))

        tail = registry.output_tail(job_id)
        assert len(tail) == OUTPUT_RING_LINES
        assert tail[0] == "line-10"
        assert tail[-1] == "line-59"

    def test_output_lines_are_truncated(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())

        registry.record_output(job_id, "x" * 900)

        assert len(registry.output_tail(job_id)[0]) == MAX_OUTPUT_LINE_CHARS

    def test_unknown_job_returns_false_and_empty(self):
        registry = JobRegistry()

        assert registry.record_output("job-nope", "x") is False
        assert registry.record_progress("job-nope") is False
        assert registry.output_tail("job-nope") == []

    def test_record_output_refreshes_progress(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())
        registry._jobs[job_id]["last_progress_at"] -= STALL_AFTER_SECONDS + 1
        assert registry.get(job_id).stalled is True

        registry.record_output(job_id, "still working")

        snapshot = registry.get(job_id)
        assert snapshot.stalled is False
        assert snapshot.progress_age_s is not None
        assert snapshot.progress_age_s < STALL_AFTER_SECONDS

    def test_snapshot_flags_stalled_after_threshold(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())
        registry._jobs[job_id]["last_progress_at"] -= STALL_AFTER_SECONDS + 5

        snapshot = registry.get(job_id)

        assert snapshot.stalled is True
        assert snapshot.progress_age_s is not None
        assert snapshot.progress_age_s >= STALL_AFTER_SECONDS

    def test_terminal_job_is_never_stalled(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())
        registry._jobs[job_id]["last_progress_at"] -= STALL_AFTER_SECONDS + 5

        registry.complete(job_id)

        assert registry.get(job_id).stalled is False

    def test_list_stalled_filters_running_jobs(self):
        registry = JobRegistry()
        registry.register(_spec(owner="sess-a", label="healthy"))
        stuck_id = registry.register(_spec(owner="sess-b", label="stuck"))
        registry._jobs[stuck_id]["last_progress_at"] -= STALL_AFTER_SECONDS + 1

        stalled = registry.list_stalled()

        assert [snapshot.job_id for snapshot in stalled] == [stuck_id]
        assert registry.list_stalled("sess-a") == []

    def test_snapshot_to_dict_includes_progress_fields(self):
        registry = JobRegistry()
        job_id = registry.register(_spec())

        payload = registry.get(job_id).to_dict()

        assert payload["stalled"] is False
        assert "progress_age_s" in payload
