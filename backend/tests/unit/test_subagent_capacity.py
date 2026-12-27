"""P2-R：全局子代理容量治理（SubagentCapacityGovernor）单元测试。"""

from __future__ import annotations

import asyncio
from typing import List

import pytest

from backend.orchestration.subagent_capacity import (
    DEFAULT_GLOBAL_MAX_CONCURRENT,
    DEFAULT_MAX_TOTAL_PER_RUN,
    SubagentCapacityGovernor,
    get_subagent_governor,
    reset_subagent_governor,
    resolve_max_total_per_run,
)

pytestmark = pytest.mark.unit


async def _wait_until(predicate, timeout: float = 2.0) -> None:
    """轮询等待条件成立（避免依赖固定 sleep 时长）。"""
    deadline = asyncio.get_event_loop().time() + timeout
    while not predicate():
        if asyncio.get_event_loop().time() > deadline:
            raise AssertionError("condition not reached within timeout")
        await asyncio.sleep(0.005)


def test_defaults_and_initial_snapshot():
    gov = SubagentCapacityGovernor()
    snap = gov.snapshot()
    assert snap["max_concurrent"] == DEFAULT_GLOBAL_MAX_CONCURRENT
    assert snap["max_total_per_run"] == DEFAULT_MAX_TOTAL_PER_RUN
    assert snap["in_use"] == 0
    assert snap["waiting"] == 0
    assert snap["peak_in_use"] == 0
    assert snap["run_totals"] == {}
    assert snap["denied_run_total"] == 0


def test_global_concurrency_cap_queues_extra_seats():
    async def scenario():
        gov = SubagentCapacityGovernor(max_concurrent=2)
        gate = asyncio.Event()
        entered: List[int] = []

        async def worker(idx: int) -> None:
            async with gov.seat("run-a"):
                entered.append(idx)
                await gate.wait()

        tasks = [asyncio.create_task(worker(i)) for i in range(4)]
        await _wait_until(lambda: len(entered) == 2)
        await asyncio.sleep(0.01)
        snap = gov.snapshot()
        assert snap["in_use"] == 2
        assert snap["waiting"] == 2
        assert snap["peak_in_use"] == 2
        assert len(entered) == 2

        gate.set()
        await asyncio.gather(*tasks)
        snap2 = gov.snapshot()
        assert snap2["in_use"] == 0
        assert snap2["waiting"] == 0
        assert snap2["peak_in_use"] == 2
        assert sorted(entered) == [0, 1, 2, 3]

    asyncio.run(scenario())


def test_release_hands_off_slot_to_next_waiter_fifo():
    async def scenario():
        gov = SubagentCapacityGovernor(max_concurrent=1)
        order: List[str] = []
        gates = {name: asyncio.Event() for name in ("first", "second", "third")}

        async def worker(name: str) -> None:
            async with gov.seat("run-fifo"):
                order.append(name)
                await gates[name].wait()

        t1 = asyncio.create_task(worker("second"))
        await _wait_until(lambda: order == ["second"] and gov.snapshot()["in_use"] == 1)
        t2 = asyncio.create_task(worker("third"))
        t0 = asyncio.create_task(worker("first"))
        await _wait_until(lambda: gov.snapshot()["waiting"] == 2)
        assert order == ["second"]
        gates["second"].set()
        await _wait_until(lambda: order == ["second", "third"])
        gates["third"].set()
        await _wait_until(lambda: order == ["second", "third", "first"])
        gates["first"].set()
        await asyncio.gather(t0, t1, t2)
        assert gov.snapshot()["in_use"] == 0

    asyncio.run(scenario())


def test_cancel_waiting_task_does_not_leak_seat():
    async def scenario():
        gov = SubagentCapacityGovernor(max_concurrent=1)
        holder_gate = asyncio.Event()
        entered: List[str] = []

        async def holder() -> None:
            async with gov.seat("run-cancel"):
                entered.append("holder")
                await holder_gate.wait()

        async def waiter(name: str) -> None:
            async with gov.seat("run-cancel"):
                entered.append(name)

        h = asyncio.create_task(holder())
        await _wait_until(lambda: entered == ["holder"])
        w1 = asyncio.create_task(waiter("cancelled"))
        w2 = asyncio.create_task(waiter("survivor"))
        await _wait_until(lambda: gov.snapshot()["waiting"] == 2)
        w1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await w1
        holder_gate.set()
        await asyncio.gather(h, w2)
        assert "survivor" in entered
        assert "cancelled" not in entered
        snap = gov.snapshot()
        assert snap["in_use"] == 0
        assert snap["waiting"] == 0
        assert snap["peak_in_use"] == 1

    asyncio.run(scenario())


def test_cancel_of_granted_waiter_releases_slot():
    async def scenario():
        gov = SubagentCapacityGovernor(max_concurrent=1)
        seat1 = await gov.acquire("run-grant")
        waiter_task = asyncio.create_task(gov.acquire("run-grant"))
        await _wait_until(lambda: gov.snapshot()["waiting"] == 1)
        seat1.release()  # 席位被移交给 waiter_task 的 future
        waiter_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter_task
        snap = gov.snapshot()
        assert snap["in_use"] == 0
        assert snap["waiting"] == 0

    asyncio.run(scenario())


def test_seat_release_is_idempotent():
    async def scenario():
        gov = SubagentCapacityGovernor(max_concurrent=1)
        seat = await gov.acquire("run-idem")
        assert gov.snapshot()["in_use"] == 1
        seat.release()
        seat.release()
        snap = gov.snapshot()
        assert snap["in_use"] == 0

    asyncio.run(scenario())


def test_try_reserve_total_per_run_limit():
    gov = SubagentCapacityGovernor(max_total_per_run=2)
    assert gov.try_reserve_total("run-1") == (True, 1)
    assert gov.try_reserve_total("run-1") == (True, 2)
    assert gov.try_reserve_total("run-1") == (False, 2)
    # 其他 run 独立计数
    assert gov.try_reserve_total("run-2") == (True, 1)
    snap = gov.snapshot()
    assert snap["run_totals"] == {"run-1": 2, "run-2": 1}
    assert snap["denied_run_total"] == 1


def test_try_reserve_total_zero_limit_and_empty_key():
    gov = SubagentCapacityGovernor(max_total_per_run=1)
    for _ in range(5):
        assert gov.try_reserve_total("", limit=1)[0] is True
    # limit=0 → 关闭上限
    for _ in range(5):
        assert gov.try_reserve_total("run-off", limit=0)[0] is True
    assert gov.snapshot()["denied_run_total"] == 0
    # 显式 limit 覆盖默认值
    ok, used = gov.try_reserve_total("run-explicit", limit=3)
    assert ok
    assert used == 1


def test_env_override_and_reset(monkeypatch):
    monkeypatch.setenv("SAGE_GLOBAL_MAX_CONCURRENT_SUBAGENTS", "3")
    monkeypatch.setenv("SAGE_MAX_TOTAL_SUBAGENTS_PER_RUN", "5")
    reset_subagent_governor()
    try:
        gov = get_subagent_governor()
        assert gov.snapshot()["max_concurrent"] == 3
        assert gov.snapshot()["max_total_per_run"] == 5
        gov.try_reserve_total("run-x")
        assert gov.snapshot()["run_totals"] == {"run-x": 1}
    finally:
        reset_subagent_governor()
    gov2 = get_subagent_governor()
    assert gov2.snapshot()["run_totals"] == {}


def test_resolve_max_total_per_run_reads_settings_and_env(monkeypatch):
    from backend.orchestration import orch_settings

    monkeypatch.delenv("SAGE_MAX_TOTAL_SUBAGENTS_PER_RUN", raising=False)
    monkeypatch.setattr(
        orch_settings,
        "load_orch_settings",
        lambda: type("S", (), {"max_total_subagents_per_run": 7})(),
    )
    assert resolve_max_total_per_run() == 7

    monkeypatch.setenv("SAGE_MAX_TOTAL_SUBAGENTS_PER_RUN", "9")
    assert resolve_max_total_per_run() == 9

    def _boom():
        raise RuntimeError("db down")

    monkeypatch.delenv("SAGE_MAX_TOTAL_SUBAGENTS_PER_RUN", raising=False)
    monkeypatch.setattr(orch_settings, "load_orch_settings", _boom)
    assert resolve_max_total_per_run() == DEFAULT_MAX_TOTAL_PER_RUN
