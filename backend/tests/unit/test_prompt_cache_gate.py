"""PromptCacheGate 单测（2026-12-04，智能体能力优化 M5）。"""

from __future__ import annotations

import asyncio

import pytest

from backend.orchestration.prompt_cache_gate import PromptCacheGate

pytestmark = pytest.mark.unit


async def _delay(value, delay=0.01):
    await asyncio.sleep(delay)
    return value


async def _fail(exc):
    raise exc


def test_disabled_passes_through_to_gather():
    """enabled=False → 行为等同 asyncio.gather（并发，无延迟）。"""
    gate = PromptCacheGate(enabled=False)
    started: list = []

    async def task(value):
        started.append(value)
        await asyncio.sleep(0.01)
        return value

    results = asyncio.run(
        gate.gather([task("a"), task("b"), task("c")], prefix_key="k")
    )
    assert results == ["a", "b", "c"]
    # 全部并发启动（首任务不与其余串行）
    assert set(started) == {"a", "b", "c"}


def test_single_task_below_min_group():
    """任务数 < min_group → 直接 gather（单任务无首任务串行开销）。"""
    gate = PromptCacheGate(enabled=True, min_group=2)
    results = asyncio.run(gate.gather([_delay("x")], prefix_key="k"))
    assert results == ["x"]


def test_empty_input():
    """空输入 → 空结果。"""
    gate = PromptCacheGate()
    assert asyncio.run(gate.gather([], prefix_key="k")) == []


def test_first_task_seeds_then_rest_concurrent():
    """首任务先完成，其余才启动；返回值顺序不变。"""
    gate = PromptCacheGate(enabled=True, min_group=2)
    order: list = []

    async def first():
        order.append("first-start")
        await asyncio.sleep(0.02)
        order.append("first-done")
        return "F"

    async def rest(value):
        order.append(f"rest-{value}-start")
        await asyncio.sleep(0.01)
        return value

    results = asyncio.run(
        gate.gather([first(), rest("A"), rest("B")], prefix_key="k")
    )
    assert results == ["F", "A", "B"]
    # 首任务必须先于其余启动
    assert order[0] == "first-start"
    assert order[1] == "first-done"


def test_first_task_failure_still_runs_rest_then_raises():
    """首任务失败 → 其余照常并发，最后重抛首个异常。"""
    gate = PromptCacheGate(enabled=True, min_group=2)
    completed: list = []

    async def failing():
        raise RuntimeError("seed failed")

    async def good(value):
        await asyncio.sleep(0.01)
        completed.append(value)
        return value

    with pytest.raises(RuntimeError, match="seed failed"):
        asyncio.run(
            gate.gather([failing(), good("A"), good("B")], prefix_key="k")
        )
    # 其余任务仍完成
    assert sorted(completed) == ["A", "B"]


def test_rest_task_failure_propagates():
    """首任务成功、其余任务中任一失败 → 重抛该异常。"""
    gate = PromptCacheGate(enabled=True, min_group=2)

    async def good():
        return "OK"

    with pytest.raises(ValueError, match="rest boom"):
        asyncio.run(
            gate.gather(
                [good(), _fail(ValueError("rest boom"))], prefix_key="k"
            )
        )


def test_cancelled_error_propagates_immediately():
    """首任务被取消 → CancelledError 立即向上透传，不吞。"""
    gate = PromptCacheGate(enabled=True, min_group=2)

    async def cancelled():
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(gate.gather([cancelled()], prefix_key="k"))


def test_min_group_1_triggers_seeding():
    """min_group=1 时单任务也走闸门（仍语义正确）。"""
    gate = PromptCacheGate(enabled=True, min_group=1)
    started: list = []

    async def task():
        started.append("t")
        return "x"

    results = asyncio.run(gate.gather([task()], prefix_key="k"))
    assert results == ["x"]
    assert started == ["t"]


def test_return_order_matches_input_order():
    """返回值顺序与输入协程顺序一致。"""
    gate = PromptCacheGate(enabled=True, min_group=2)
    results = asyncio.run(
        gate.gather([_delay(i, 0.001) for i in range(5)], prefix_key="k")
    )
    assert results == [0, 1, 2, 3, 4]
