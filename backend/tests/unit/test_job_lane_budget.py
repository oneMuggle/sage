"""J9：per-owner 串行 lane + 组预算（JobRegistry 准入）单元测试。

覆盖：
- 同一 owner 的第二个 ``job`` 通道作业进入 ``pending`` 排队；
- 全局组预算（``JOB_GROUP_BUDGET``）封顶跨 owner 的并发；
- 槽位释放后按 FIFO 提升排队作业并触发 ``starter``；
- 排队期间取消 → ``KILLED`` + ``on_pending_cancel`` 回调；
- 空 ``channel``（闲时任务等）豁免两道门；
- 原有 owner 并发上限（``RuntimeError``）保持不变；
- 跨线程/跨循环提升（同步取消路由跑在线程池的真实路径）；
- 排队状态持久化为 ``pending``。
"""

from __future__ import annotations

import asyncio
import threading
from typing import List

import pytest

from backend.data.background_job_repository import BackgroundJobRepository
from backend.domain.job import JOB_CHANNEL, JobKind, JobSpec, JobStatus
from backend.services.job_registry import JobRegistry, reset_job_registry


def _spec(owner: str = "sess-1", channel: str = JOB_CHANNEL) -> JobSpec:
    return JobSpec(
        kind=JobKind.AGENT,
        label=f"job-{owner}",
        owner_session_id=owner,
        channel=channel,
    )


@pytest.fixture(autouse=True)
def _clean_singleton():
    reset_job_registry()
    yield
    reset_job_registry()


class TestOwnerLane:
    def test_second_job_of_same_owner_queues(self):
        registry = JobRegistry()
        started: List[str] = []

        first = registry.register(_spec("s1"), starter=started.append)
        second = registry.register(_spec("s1"), starter=started.append)

        assert registry.status_of(first) is JobStatus.RUNNING
        assert registry.status_of(second) is JobStatus.PENDING
        # 排队的作业不会提前起跑
        assert started == [first]

    def test_queue_promotes_in_fifo_order_on_finish(self):
        registry = JobRegistry()
        started: List[str] = []

        first = registry.register(_spec("s1"), starter=started.append)
        second = registry.register(_spec("s1"), starter=started.append)
        third = registry.register(_spec("s1"), starter=started.append)
        assert started == [first]

        registry.complete(first)
        assert registry.status_of(second) is JobStatus.RUNNING
        assert started == [first, second]

        registry.complete(second)
        assert registry.status_of(third) is JobStatus.RUNNING
        assert started == [first, second, third]

    def test_lanes_are_independent_across_owners(self):
        registry = JobRegistry()

        registry.register(_spec("a"))
        queued = registry.register(_spec("a"))
        other = registry.register(_spec("b"))

        assert registry.status_of(queued) is JobStatus.PENDING
        # owner b 的 lane 独立，不受 owner a 排队影响
        assert registry.status_of(other) is JobStatus.RUNNING

    def test_stopping_job_still_occupies_lane(self):
        registry = JobRegistry()
        first = registry.register(_spec("s1"))
        # 模拟执行体进入 STOPPING（取消已请求、尚未收敛）
        registry._jobs[first]["status"] = JobStatus.STOPPING
        second = registry.register(_spec("s1"))
        assert registry.status_of(second) is JobStatus.PENDING


class TestGroupBudget:
    def test_budget_caps_cross_owner_concurrency(self):
        registry = JobRegistry()
        budget = registry.JOB_GROUP_BUDGET
        assert budget >= 1

        running = [registry.register(_spec(f"owner-{i}")) for i in range(budget)]
        for job_id in running:
            assert registry.status_of(job_id) is JobStatus.RUNNING

        overflow = registry.register(_spec("owner-overflow"))
        assert registry.status_of(overflow) is JobStatus.PENDING

    def test_budget_slot_freed_by_any_owner_admits_queue_head(self):
        registry = JobRegistry()
        budget = registry.JOB_GROUP_BUDGET
        first = registry.register(_spec("owner-0"))
        for i in range(1, budget):
            registry.register(_spec(f"owner-{i}"))
        queued = registry.register(_spec("owner-queue"))
        assert registry.status_of(queued) is JobStatus.PENDING

        registry.complete(first)
        assert registry.status_of(queued) is JobStatus.RUNNING

    def test_queued_job_does_not_consume_budget(self):
        """排队中的作业不占槽位：否则预算满时无人可被提升，形成死锁。"""
        registry = JobRegistry()
        budget = registry.JOB_GROUP_BUDGET
        jobs = [registry.register(_spec(f"o-{i}")) for i in range(budget)]
        queued = registry.register(_spec("o-queued"))
        assert registry.status_of(queued) is JobStatus.PENDING
        running_count = sum(
            1 for job_id in jobs if registry.status_of(job_id) is JobStatus.RUNNING
        )
        assert running_count == budget


class TestPendingCancel:
    def test_cancel_pending_marks_killed_and_fires_handler(self):
        registry = JobRegistry()
        cancelled: List[str] = []
        registry.register(_spec("s1"))
        queued = registry.register(_spec("s1"), on_pending_cancel=cancelled.append)

        assert registry.cancel(queued, cause="caller") is True
        assert registry.status_of(queued) is JobStatus.KILLED
        assert cancelled == [queued]

    def test_cancelled_pending_job_never_starts(self):
        registry = JobRegistry()
        started: List[str] = []
        first = registry.register(_spec("s1"), starter=started.append)
        queued = registry.register(_spec("s1"), starter=started.append)
        registry.cancel(queued)

        registry.complete(first)
        # 被取消的排队作业不会被提升
        assert started == [first]
        assert registry.status_of(queued) is JobStatus.KILLED

    def test_cancelled_pending_job_does_not_block_lane(self):
        registry = JobRegistry()
        first = registry.register(_spec("s1"))
        queued = registry.register(_spec("s1"))
        registry.cancel(queued)

        follow_up = registry.register(_spec("s1"))
        # lane 仍被第一个 RUNNING 作业占用
        assert registry.status_of(follow_up) is JobStatus.PENDING
        registry.complete(first)
        assert registry.status_of(follow_up) is JobStatus.RUNNING
        assert registry.status_of(queued) is JobStatus.KILLED

    def test_double_cancel_pending_is_idempotent(self):
        registry = JobRegistry()
        cancelled: List[str] = []
        registry.register(_spec("s1"))
        queued = registry.register(_spec("s1"), on_pending_cancel=cancelled.append)

        assert registry.cancel(queued) is True
        assert registry.cancel(queued) is False
        assert cancelled == [queued]


class TestExemptChannel:
    def test_empty_channel_bypasses_lane_and_budget(self):
        registry = JobRegistry()
        for _ in range(registry.JOB_GROUP_BUDGET + 2):
            job_id = registry.register(_spec("s1", channel=""))
            assert registry.status_of(job_id) is JobStatus.RUNNING
            registry.complete(job_id)

    def test_exempt_jobs_do_not_consume_budget(self):
        registry = JobRegistry()
        budget = registry.JOB_GROUP_BUDGET
        for i in range(budget + 2):
            registry.register(_spec(f"o-{i}", channel=""))

        gated = registry.register(_spec("gated"))
        assert registry.status_of(gated) is JobStatus.RUNNING


class TestOwnerLimitUnchanged:
    def test_owner_concurrency_limit_still_raises(self):
        registry = JobRegistry()
        # 默认通道不受 lane 限制；用 MAX_CONCURRENT_PER_OWNER 填满。
        for _ in range(registry.MAX_CONCURRENT_PER_OWNER):
            registry.register(_spec("s-limit", channel=""))

        with pytest.raises(RuntimeError, match="owner_concurrency_limit"):
            registry.register(_spec("s-limit", channel=""))


class TestCrossThreadPromotion:
    def test_complete_from_worker_thread_promotes(self):
        """同步取消路由跑在线程池：终态写入不能依赖事件循环。"""
        registry = JobRegistry()
        started: List[str] = []
        first = registry.register(_spec("s1"), starter=started.append)
        queued = registry.register(_spec("s1"), starter=started.append)
        assert started == [first]

        thread = threading.Thread(target=registry.complete, args=(first,))
        thread.start()
        thread.join()

        # 注册时无运行中循环 → 提升时直接调用 starter（不依赖 call_soon）
        assert registry.status_of(queued) is JobStatus.RUNNING
        assert started == [first, queued]

    @pytest.mark.asyncio()
    async def test_complete_from_thread_dispatches_to_registrant_loop(self):
        registry = JobRegistry()
        started: List[str] = []
        first = registry.register(_spec("s1"), starter=started.append)
        queued = registry.register(_spec("s1"), starter=started.append)
        assert started == [first]

        thread = threading.Thread(target=registry.complete, args=(first,))
        thread.start()
        thread.join()
        # starter 经 call_soon_threadsafe 投递到注册时的循环
        await asyncio.sleep(0.05)

        assert registry.status_of(queued) is JobStatus.RUNNING
        assert started == [first, queued]

    @pytest.mark.asyncio()
    async def test_starter_failure_marks_job_failed(self):
        registry = JobRegistry()

        def _boom(_job_id: str) -> None:
            raise RuntimeError("starter exploded")

        job_id = registry.register(_spec("s1"), starter=_boom)
        assert registry.status_of(job_id) is JobStatus.FAILED


class TestPersistence:
    def test_pending_status_is_persisted(self):
        repo = BackgroundJobRepository()
        registry = JobRegistry(repository=repo)
        registry.register(_spec("s1"))
        queued = registry.register(_spec("s1"))

        row = repo.get(queued)
        assert row is not None
        assert row["status"] == "pending"
        assert row["progress_reason"] == "queued"

    def test_promoted_job_persists_running(self):
        repo = BackgroundJobRepository()
        registry = JobRegistry(repository=repo)
        first = registry.register(_spec("s1"))
        queued = registry.register(_spec("s1"))
        registry.complete(first)

        row = repo.get(queued)
        assert row is not None
        assert row["status"] == "running"
        assert row["progress_reason"] == "admitted"
