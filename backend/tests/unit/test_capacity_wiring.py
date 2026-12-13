"""O10 容量组接线测试：进化 / 审阅 / 记忆三条后台路径的准入行为。

覆盖：
- 进化重任务走 ``evolution/heavy`` 预留通道，轻任务走组共享池；
- 进化任务被拒 → 终态 failed + 手动通知 + 任务体不执行（不悬空）；
- 审阅 worker 被拒 → **不出队**（事件保持 pending），准入后处理并释放租约；
- 记忆提取被拒 → 请求放回队列稍后重试，准入后处理并释放租约。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Callable, List, Optional, Tuple

import pytest

from backend.domain.capacity import (
    CapacityDenial,
    CapacityGroup,
    CapacityLane,
    CapacityLease,
)
from backend.domain.time_utils import utc_now

pytestmark = pytest.mark.unit


class _ScriptedCoordinator:
    """按脚本先拒绝 N 次、之后放行的假协调器（记录全部调用）。"""

    def __init__(self, denials_before_admission: int = 0) -> None:
        self.remaining_denials = denials_before_admission
        self.acquire_calls: List[Tuple[str, str]] = []
        self.released: List[Optional[CapacityLease]] = []
        self._next_lease = 0

    def acquire(
        self,
        group: str,
        lane: str = "",
        holder: Optional[str] = None,
    ) -> Tuple[Optional[CapacityLease], Optional[CapacityDenial]]:
        self.acquire_calls.append((group, lane))
        if self.remaining_denials > 0:
            self.remaining_denials -= 1
            return (
                None,
                CapacityDenial(
                    group=group,
                    lane=lane,
                    reason="group_exhausted",
                    detail="容量组预留槽已满（兄弟组不可借用）",
                ),
            )
        self._next_lease += 1
        now = utc_now()
        return (
            CapacityLease(
                lease_id=f"lease-{self._next_lease}",
                group=group,
                lane=lane,
                holder="test",
                acquired_at=now,
                expires_at=now + timedelta(seconds=90),
                untracked=True,
            ),
            None,
        )

    def release(self, lease: Optional[CapacityLease]) -> None:
        self.released.append(lease)


# ─── 进化任务 ─────────────────────────────────────────────────────────


class _Task:
    """最小任务桩：记录是否执行过。"""

    def __init__(self) -> None:
        self.ran = False
        self.progress_reporter = None
        self.cancel_check = None

    def set_progress_reporter(self, reporter) -> None:  # noqa: ANN001 — 接口契约
        self.progress_reporter = reporter

    def set_cancel_check(self, checker) -> None:  # noqa: ANN001 — 接口契约
        self.cancel_check = checker

    def run(self):
        self.ran = True
        return {"ok": 1}


@pytest.fixture()
def evolution_registry():
    from backend.scheduler.evolution_run_registry import get_evolution_run_registry
    from backend.services import notification_outbox

    registry = get_evolution_run_registry()
    registry.reset()
    notification_outbox.drain_outbox()
    yield registry
    registry.reset()
    notification_outbox.drain_outbox()


class TestEvolutionCapacity:
    def test_heavy_task_uses_reserved_lane_light_uses_shared(
        self, monkeypatch, evolution_registry
    ) -> None:
        from backend.scheduler import evolution_runner

        fake = _ScriptedCoordinator()
        monkeypatch.setattr(evolution_runner, "get_capacity_coordinator", lambda: fake)

        lease, denial = evolution_runner._acquire_capacity("memory_reflection")
        assert denial is None
        assert lease is not None
        assert fake.acquire_calls == [
            (CapacityGroup.EVOLUTION.value, CapacityLane.EVOLUTION_HEAVY.value)
        ]

        evolution_runner._acquire_capacity("memory_pruning")
        assert fake.acquire_calls[-1] == (CapacityGroup.EVOLUTION.value, "")

    def test_denial_fails_run_without_executing_task(
        self, monkeypatch, evolution_registry
    ) -> None:
        from backend.scheduler import evolution_runner
        from backend.scheduler.evolution_run_registry import STATE_FAILED
        from backend.services import notification_outbox

        fake = _ScriptedCoordinator(denials_before_admission=1)
        monkeypatch.setattr(evolution_runner, "get_capacity_coordinator", lambda: fake)

        task = _Task()
        result = evolution_runner.run_evolution_task(
            "memory_reflection", task, trigger="manual"
        )

        assert result is None
        # 任务体不执行：拒绝发生在 try 之前，绝不悬在 running
        assert task.ran is False
        snap = evolution_registry.snapshot("memory_reflection")
        assert snap["state"] == STATE_FAILED
        assert "容量不足" in (snap["error"] or "")

        items = notification_outbox.drain_outbox()
        assert len(items) == 1
        assert items[0]["title"] == "❌ 记忆整理失败"
        assert "容量不足" in items[0]["body"]
        # 拒绝时没有租约可释放，不应误调 release
        assert fake.released == []

    def test_admission_releases_lease_after_success(
        self, monkeypatch, evolution_registry
    ) -> None:
        from backend.scheduler import evolution_runner

        fake = _ScriptedCoordinator()
        monkeypatch.setattr(evolution_runner, "get_capacity_coordinator", lambda: fake)

        task = _Task()
        result = evolution_runner.run_evolution_task(
            "memory_pruning", task, trigger="scheduled"
        )

        assert result == {"ok": 1}
        assert task.ran is True
        assert len(fake.released) == 1
        assert fake.released[0] is not None


# ─── 审阅 worker ──────────────────────────────────────────────────────


def _stop_after_first_wait(queue) -> Callable[..., bool]:
    """让 ``_wake.wait`` 第一次调用即结束循环（免起真实线程）。"""

    def _wait(timeout: Optional[float] = None) -> bool:
        queue.running = False
        return False

    return _wait


class TestReviewWorkerCapacity:
    def test_denial_keeps_event_pending_and_skips_dequeue(
        self, tmp_path, monkeypatch
    ) -> None:
        from backend.skills import review_queue as review_queue_mod

        fake = _ScriptedCoordinator(denials_before_admission=99)
        monkeypatch.setattr(
            review_queue_mod, "get_capacity_coordinator", lambda: fake
        )
        queue = review_queue_mod.ReviewQueue(str(tmp_path / "review.db"))
        dequeued: List[int] = []
        monkeypatch.setattr(queue, "_has_pending_event", lambda: True)
        monkeypatch.setattr(queue, "_dequeue_next", lambda: dequeued.append(1))
        monkeypatch.setattr(queue._wake, "wait", _stop_after_first_wait(queue))

        queue.running = True
        queue._worker_loop()

        # 被拒不碰队列：不出队、不写库、没有租约可释放
        assert dequeued == []
        assert len(fake.acquire_calls) == 1
        assert fake.acquire_calls[0] == (CapacityGroup.REVIEW.value, "")
        assert fake.released == []

    def test_admitted_event_processed_and_lease_released(
        self, tmp_path, monkeypatch
    ) -> None:
        from backend.skills import review_queue as review_queue_mod

        fake = _ScriptedCoordinator()
        monkeypatch.setattr(
            review_queue_mod, "get_capacity_coordinator", lambda: fake
        )
        queue = review_queue_mod.ReviewQueue(str(tmp_path / "review.db"))
        event = review_queue_mod.ReviewEvent(
            id=1,
            trigger_type="repeated_patterns",
            session_id="s1",
            context={},
            status="pending",
            created_at=0,
        )
        processed: List[int] = []
        probe_calls = {"n": 0}

        def _probe() -> bool:
            probe_calls["n"] += 1
            return probe_calls["n"] == 1

        monkeypatch.setattr(queue, "_has_pending_event", _probe)
        monkeypatch.setattr(queue, "_dequeue_next", lambda: event)
        monkeypatch.setattr(queue, "_process_event", lambda e: processed.append(e.id))
        monkeypatch.setattr(queue, "_mark_done", lambda event_id: None)
        monkeypatch.setattr(queue._wake, "wait", _stop_after_first_wait(queue))

        queue.running = True
        queue._worker_loop()

        assert processed == [1]
        assert len(fake.released) == 1
        assert fake.released[0] is not None


# ─── 记忆提取 ─────────────────────────────────────────────────────────


class TestMemoryExtractorCapacity:
    @pytest.mark.asyncio()
    async def test_denial_requeues_then_processes(self, monkeypatch) -> None:
        from backend.memory import async_extractor as extractor_mod

        fake = _ScriptedCoordinator(denials_before_admission=1)
        monkeypatch.setattr(
            extractor_mod, "get_capacity_coordinator", lambda: fake
        )
        processed: List[str] = []

        async def fake_process(request) -> None:  # noqa: ANN001 — 接口契约
            processed.append(request.user_text)

        queue = extractor_mod.MemoryExtractionQueue()
        monkeypatch.setattr(queue, "_process", fake_process)
        queue.submit(
            extractor_mod.ExtractionRequest(
                memory_port=object(),
                extractor=object(),
                user_text="hi",
                assistant_text="yo",
                session_id="s1",
                enabled=True,
            )
        )
        try:
            # 拒绝 → 放回队列 → 1s 后重试 → 第二次准入并处理
            await queue.drain(timeout=5.0)
        finally:
            queue.stop()

        assert processed == ["hi"]
        assert queue.completed == 1
        assert queue.failed == 0
        assert len(fake.acquire_calls) == 2
        assert fake.acquire_calls[0] == (CapacityGroup.MEMORY.value, "")
        # 拒绝那次没有租约，只有准入那次被释放
        assert len(fake.released) == 1
        assert fake.released[0] is not None
