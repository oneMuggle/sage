"""EvolutionTrigger 单元测试。

覆盖：
- 写入计数达阈值 → 触发 memory_reflection（incremental_consolidation 标签）
- 爆发检测 → 触发 burst_dedupe
- 冲突 ADD → 触发 conflict_add_reflection
- 防抖（cooldown）
- scheduler_service 缺失时静默 no-op
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from backend.scheduler.evolution_trigger import EvolutionTrigger


@pytest.fixture()
def mock_scheduler():
    scheduler = MagicMock()
    scheduler.launch_evolution_task = MagicMock()
    return scheduler


@pytest.fixture()
def trigger(mock_scheduler):
    """写入阈值场景 —— burst_threshold 调高避免与爆发检测互相干扰。"""
    return EvolutionTrigger(
        scheduler_service=mock_scheduler,
        write_threshold=3,
        burst_threshold=100,
        burst_window_s=60.0,
        cooldown_s=0.0,  # 测试中禁用冷却
    )


@pytest.fixture()
def burst_trigger(mock_scheduler):
    """爆发检测场景 —— write_threshold 调高避免与写入阈值互相干扰。"""
    return EvolutionTrigger(
        scheduler_service=mock_scheduler,
        write_threshold=100,
        burst_threshold=2,
        burst_window_s=60.0,
        cooldown_s=0.0,
    )


def _run(coro):
    return asyncio.run(coro)


class TestWriteThreshold:
    def test_below_threshold_no_trigger(self, trigger, mock_scheduler):
        _run(trigger.on_memory_written("m1", scope="user"))
        _run(trigger.on_memory_written("m2", scope="user"))
        mock_scheduler.launch_evolution_task.assert_not_called()

    def test_at_threshold_triggers_consolidation(self, trigger, mock_scheduler):
        for i in range(3):
            _run(trigger.on_memory_written(f"m{i}", scope="user"))
        mock_scheduler.launch_evolution_task.assert_called_once_with(
            "memory_reflection", trigger="incremental_consolidation"
        )

    def test_counter_resets_after_trigger(self, trigger, mock_scheduler):
        for i in range(3):
            _run(trigger.on_memory_written(f"m{i}", scope="user"))
        assert mock_scheduler.launch_evolution_task.call_count == 1
        # 再写 2 条不应再触发
        _run(trigger.on_memory_written("m3", scope="user"))
        _run(trigger.on_memory_written("m4", scope="user"))
        assert mock_scheduler.launch_evolution_task.call_count == 1


class TestBurstDetection:
    def test_burst_triggers_dedupe(self, burst_trigger, mock_scheduler):
        _run(burst_trigger.on_memory_written("m1", scope="user"))
        _run(burst_trigger.on_memory_written("m2", scope="user"))
        mock_scheduler.launch_evolution_task.assert_called_once_with(
            "memory_reflection", trigger="burst_dedupe"
        )

    def test_burst_window_cleared_after_trigger(self, burst_trigger, mock_scheduler):
        _run(burst_trigger.on_memory_written("m1", scope="user"))
        _run(burst_trigger.on_memory_written("m2", scope="user"))
        assert mock_scheduler.launch_evolution_task.call_count == 1
        # 再写一条不应再触发爆发（窗口已清空）
        _run(burst_trigger.on_memory_written("m3", scope="user"))
        assert mock_scheduler.launch_evolution_task.call_count == 1


class TestConflictAdd:
    def test_conflict_add_triggers_reflection(self, trigger, mock_scheduler):
        _run(trigger.on_conflict_add("m1", scope="user"))
        mock_scheduler.launch_evolution_task.assert_called_once_with(
            "memory_reflection", trigger="conflict_add_reflection"
        )


class TestCooldown:
    def test_cooldown_prevents_repeat(self, mock_scheduler):
        trigger = EvolutionTrigger(
            scheduler_service=mock_scheduler,
            write_threshold=1,
            cooldown_s=300.0,
        )
        _run(trigger.on_memory_written("m1", scope="user"))
        assert mock_scheduler.launch_evolution_task.call_count == 1
        # 第二次应被冷却拦截
        _run(trigger.on_memory_written("m2", scope="user"))
        assert mock_scheduler.launch_evolution_task.call_count == 1


class TestNoScheduler:
    def test_no_scheduler_silent(self):
        trigger = EvolutionTrigger(write_threshold=1, cooldown_s=0.0)
        # 不抛异常
        _run(trigger.on_memory_written("m1", scope="user"))
        assert trigger.trigger_counts.get("incremental_consolidation", 0) == 1


class TestScopeSeparation:
    def test_different_scopes_independent(self, trigger, mock_scheduler):
        _run(trigger.on_memory_written("m1", scope="user"))
        _run(trigger.on_memory_written("m2", scope="project", project_key="proj1"))
        # 各 scope 只有 1 条，不触发
        mock_scheduler.launch_evolution_task.assert_not_called()


class TestReset:
    def test_reset_clears_all(self, trigger, mock_scheduler):
        _run(trigger.on_memory_written("m1", scope="user"))
        trigger.reset()
        assert trigger.trigger_counts == {}


class _PlainScheduler:
    """普通类 scheduler —— 绑定方法每次访问都是新对象。

    MagicMock 的属性访问返回同一对象，无法暴露「二次 getattr 后用 `is`
    判定来源」的缺陷；本替身用于回归覆盖真实 SchedulerService 形态。
    """

    def __init__(self):
        self.calls = []

    def launch_evolution_task(self, name, trigger=None):
        self.calls.append((name, trigger))


class TestPlainSchedulerBinding:
    def test_trigger_kwarg_passed_to_plain_object(self):
        """真实形态 scheduler 必须收到 trigger= 参数。"""
        scheduler = _PlainScheduler()
        trigger = EvolutionTrigger(
            scheduler_service=scheduler,
            write_threshold=1,
            burst_threshold=100,
            cooldown_s=0.0,
        )
        _run(trigger.on_memory_written("m1", scope="user"))
        assert scheduler.calls == [
            ("memory_reflection", "incremental_consolidation")
        ]

    def test_conflict_trigger_kwarg_passed_to_plain_object(self):
        scheduler = _PlainScheduler()
        trigger = EvolutionTrigger(
            scheduler_service=scheduler,
            write_threshold=100,
            burst_threshold=100,
            cooldown_s=0.0,
        )
        _run(trigger.on_conflict_add("m1", scope="user"))
        assert scheduler.calls == [("memory_reflection", "conflict_add_reflection")]

    def test_fallback_to_run_evolution_task_now(self):
        """只有 run_evolution_task_now 时回退调用，且不传 trigger。"""

        class _RunNowOnly:
            def __init__(self):
                self.calls = []

            def run_evolution_task_now(self, name):
                self.calls.append(name)

        scheduler = _RunNowOnly()
        trigger = EvolutionTrigger(
            scheduler_service=scheduler,
            write_threshold=1,
            burst_threshold=100,
            cooldown_s=0.0,
        )
        _run(trigger.on_memory_written("m1", scope="user"))
        assert scheduler.calls == ["memory_reflection"]


class TestNotifyMemoryWrite:
    def test_add_triggers_conflict_reflection(self, monkeypatch):
        """统一通知入口：写入会计数，ADD 额外触发即时反思。"""
        from backend.scheduler import evolution_trigger as mod

        class _SpyTrigger:
            def __init__(self):
                self.calls = []

            async def on_memory_written(self, memory_id, scope=None, project_key=None):
                self.calls.append(("written", memory_id, scope, project_key))

            async def on_conflict_add(self, memory_id, scope=None, project_key=None):
                self.calls.append(("conflict_add", memory_id, scope, project_key))

        spy = _SpyTrigger()
        monkeypatch.setattr(mod, "get_evolution_trigger", lambda: spy)

        _run(mod.notify_memory_write(None, "m1", "add", "sess-1"))

        assert spy.calls == [
            ("written", "m1", "user", None),
            ("conflict_add", "m1", "user", None),
        ]
