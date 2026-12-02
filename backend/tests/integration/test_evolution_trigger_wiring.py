"""事件驱动触发器的端到端接线测试（main 分支：MemoryAdapter 写入路径）。

覆盖真实链路（而非各组件的孤立单测）：

    MemoryAdapter.store
      → _resolve_conflict（冲突消解返回 ADD）
      → _notify_evolution_trigger
      → EvolutionTrigger.on_memory_written / on_conflict_add
      → scheduler_service.launch_evolution_task

main 分支没有 win7 的 MemoryLifecycleManager，触发器在适配器持久化
路径（store / _resolve_conflict）接线。单元测试
（backend/tests/unit/test_evolution_trigger.py）只验证触发器自身的计数
与防抖逻辑；本文件验证「记忆写入 → 进化任务被调度」这条链路确实接通。
"""

from __future__ import annotations

import asyncio

import pytest

from backend.adapters.out.memory.adapter import MemoryAdapter
from backend.scheduler import evolution_trigger as trigger_module
from backend.scheduler.evolution_trigger import EvolutionTrigger

_FACT_CONTENT = "项目使用 pydantic 2.x，不支持 1.x 配置写法"


def _run(coro):
    """运行协程并在结束后关闭 loop —— 隔离于套件中其他测试的全局 loop 状态。"""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class _PlainMemoryManager:
    """无冲突消解器的 MemoryManager 替身（类级探测失败 → 直接 memorize）。"""

    episodic = None  # 无 episodic 层 → scope 解析退回 "user"
    summary_store = None

    def __init__(self) -> None:
        self.written: list = []

    def memorize(self, **kwargs):
        self.written.append(kwargs)
        return "mem-1"


class _ConflictMemoryManager(_PlainMemoryManager):
    """带冲突消解器的替身；``memorize_with_conflict_check`` 返回给定 op。"""

    def __init__(self, op: str = "add", raises: bool = False) -> None:
        super().__init__()
        self._conflict_op = op
        self._conflict_raises = raises

    def memorize_with_conflict_check(self, **kwargs):
        if self._conflict_raises:
            raise RuntimeError("conflict resolver unavailable")
        self.written.append(kwargs)
        return "mem-1", self._conflict_op


class _RecordingScheduler:
    """记录 launch_evolution_task 调用的 scheduler 替身。"""

    def __init__(self) -> None:
        self.calls: list = []

    def launch_evolution_task(self, task_name, trigger=None):
        self.calls.append((task_name, trigger))


@pytest.fixture()
def scheduler():
    return _RecordingScheduler()


@pytest.fixture()
def trigger(scheduler):
    """真实 EvolutionTrigger —— 写入阈值设为 1 让链路立即可观测。"""
    return EvolutionTrigger(
        scheduler_service=scheduler,
        write_threshold=1,
        burst_threshold=1000,
        burst_window_s=60.0,
        cooldown_s=0.0,
    )


@pytest.fixture()
def restore_singleton():
    """把全局触发器单例还原，避免污染同进程其他测试。"""
    original = trigger_module._trigger_instance  # noqa: SLF001
    yield original
    trigger_module._trigger_instance = original  # noqa: SLF001


def _make_adapter(manager) -> MemoryAdapter:
    adapter = MemoryAdapter(manager)
    adapter.vector_store = None  # 不落向量库，聚焦触发链路
    return adapter


def _store(adapter: MemoryAdapter) -> None:
    _run(adapter.store(content=_FACT_CONTENT, session_id="sess-1"))


class TestTriggerWiring:
    def test_conflict_add_schedules_reflection(self, trigger, restore_singleton, scheduler):
        """冲突消解返回 ADD → 立即调度 memory_reflection。"""
        trigger_module._trigger_instance = trigger  # noqa: SLF001
        adapter = _make_adapter(_ConflictMemoryManager(op="add"))

        _store(adapter)

        assert ("memory_reflection", "conflict_add_reflection") in scheduler.calls

    def test_write_threshold_schedules_consolidation(self, trigger, restore_singleton, scheduler):
        """写入计数达阈值 → 调度 memory_consolidation。"""
        trigger_module._trigger_instance = trigger  # noqa: SLF001
        adapter = _make_adapter(_PlainMemoryManager())

        _store(adapter)

        assert ("memory_consolidation", "incremental_consolidation") in scheduler.calls

    def test_conflict_failure_falls_back_without_conflict_trigger(
        self, trigger, restore_singleton, scheduler
    ):
        """冲突消解抛错 → 退回 memorize，只触发写入事件，不触发冲突反思。"""
        trigger_module._trigger_instance = trigger  # noqa: SLF001
        adapter = _make_adapter(_ConflictMemoryManager(raises=True))

        _store(adapter)

        assert ("memory_consolidation", "incremental_consolidation") in scheduler.calls
        assert ("memory_reflection", "conflict_add_reflection") not in scheduler.calls

    def test_missing_scheduler_is_noop(self, restore_singleton):
        """无 scheduler_service 时链路不抛异常（静默 no-op）。"""
        trigger_module._trigger_instance = EvolutionTrigger(  # noqa: SLF001
            scheduler_service=None,
            write_threshold=1,
            burst_threshold=1000,
            cooldown_s=0.0,
        )
        adapter = _make_adapter(_PlainMemoryManager())

        _store(adapter)

        assert trigger_module._trigger_instance.trigger_counts  # noqa: SLF001
