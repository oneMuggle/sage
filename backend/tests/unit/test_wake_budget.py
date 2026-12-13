"""M5 Wake 预算 + 完成通知路由 单元测试。

覆盖：
- ``MAX_CONSECUTIVE_WAKE_BUDGET`` 默认值与自定义值
- followup 路径消耗预算、预算耗尽后通知暂存
- ``reset_wake_budget``（用户交互）重置预算
- 预算按会话隔离
- 暂存通知在下一次投递时合并送达，送达后清空
- 路由：injector 接受 → inject；injector 拒绝/异常 → 降级 followup
- 同步 / 异步 injector 均可
- ``format_wake_note`` 文案
- 风暴窗口：窗口内共享预算，超窗恢复
- 投递失败 / 超时：归还预算 + 通知暂存（不丢通知）
- ``take_deferred_notes`` / ``restore_deferred_notes``
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional
from unittest.mock import AsyncMock, Mock

import pytest

from backend.domain.wake import Wake, WakeKind, WakeState, to_utc_iso
from backend.orchestration import wake_scheduler as wake_scheduler_mod
from backend.orchestration.wake_scheduler import (
    MAX_CONSECUTIVE_WAKE_BUDGET,
    WakeScheduler,
    format_wake_note,
)

pytestmark = pytest.mark.unit


def _wake(
    wake_id: str = "wake-1",
    session_id: str = "sess-1",
    kind: WakeKind = WakeKind.TIMER,
    note: str = "继续",
) -> Wake:
    return Wake(
        id=wake_id,
        session_id=session_id,
        kind=kind,
        state=WakeState.DUE,
        fire_at=to_utc_iso(datetime.now(timezone.utc) - timedelta(minutes=1)),  # noqa: UP017 — py3.8 无 datetime.UTC
        note=note,
    )


def _store(wakes: Optional[List[Wake]] = None) -> Mock:
    store = Mock()
    store.get_due_wakes = Mock(return_value=list(wakes or []))
    store.mark_fired = Mock()
    return store


def _scheduler(
    wakes: Optional[List[Wake]] = None,
    *,
    injector: Any = None,
    max_consecutive_wakes: int = MAX_CONSECUTIVE_WAKE_BUDGET,
) -> Any:
    resumer = AsyncMock()
    sched = WakeScheduler(
        _store(wakes),
        resumer,
        injector=injector,
        max_consecutive_wakes=max_consecutive_wakes,
    )
    sched._resumer_mock = resumer  # type: ignore[attr-defined]
    return sched


# ------------------------------------------------------------------ #
# 预算
# ------------------------------------------------------------------ #


class TestWakeBudget:
    def test_default_budget_is_three(self):
        assert MAX_CONSECUTIVE_WAKE_BUDGET == 3
        sched = _scheduler()
        assert sched.max_consecutive_wakes == MAX_CONSECUTIVE_WAKE_BUDGET

    async def test_followup_consumes_budget(self):
        sched = _scheduler([_wake()])
        resumed = await sched.tick()

        assert resumed == 1
        sched._resumer_mock.assert_awaited_once()  # type: ignore[attr-defined]
        status = sched.wake_budget_status("sess-1")
        assert status["used"] == 1
        assert status["limit"] == MAX_CONSECUTIVE_WAKE_BUDGET
        assert status["remaining"] == MAX_CONSECUTIVE_WAKE_BUDGET - 1
        assert status["deferred"] == 0

    async def test_budget_exhausted_defers_notification(self):
        sched = _scheduler(
            [_wake("w1"), _wake("w2")],
            max_consecutive_wakes=1,
        )
        resumed = await sched.tick()

        # 第一条走 followup，第二条预算耗尽 → 暂存
        assert resumed == 1
        assert sched._resumer_mock.await_count == 1  # type: ignore[attr-defined]
        status = sched.wake_budget_status("sess-1")
        assert status["used"] == 1
        assert status["deferred"] == 1

    async def test_reset_budget_allows_followup_again(self):
        sched = _scheduler([_wake("w1"), _wake("w2")], max_consecutive_wakes=1)
        await sched.tick()
        assert sched.wake_budget_status("sess-1")["used"] == 1

        sched.reset_wake_budget("sess-1")
        assert sched.wake_budget_status("sess-1")["used"] == 0

        sched.store.get_due_wakes = Mock(return_value=[_wake("w3")])
        resumed = await sched.tick()

        assert resumed == 1
        assert sched._resumer_mock.await_count == 2  # type: ignore[attr-defined]

    async def test_budget_is_isolated_per_session(self):
        sched = _scheduler(
            [_wake("w1", "sess-a"), _wake("w2", "sess-b")],
            max_consecutive_wakes=1,
        )
        await sched.tick()

        # sess-a 用完预算，sess-b 不受影响
        assert sched.wake_budget_status("sess-a")["used"] == 1
        assert sched.wake_budget_status("sess-b")["used"] == 1
        assert sched._resumer_mock.await_count == 2  # type: ignore[attr-defined]

    async def test_deferred_note_merged_into_next_followup(self):
        sched = _scheduler(
            [_wake("w1", note="任务A完成"), _wake("w2", note="任务B完成")],
            max_consecutive_wakes=1,
        )
        await sched.tick()

        # w2 被暂存
        assert sched.wake_budget_status("sess-1")["deferred"] == 1

        # 用户交互 → 预算重置；下一条 wake 触发 followup，合并暂存通知
        sched.reset_wake_budget("sess-1")
        sched.store.get_due_wakes = Mock(
            return_value=[_wake("w3", note="任务C完成")]
        )
        resumed = await sched.tick()

        assert resumed == 1
        payload = sched._resumer_mock.await_args[0][0]  # type: ignore[attr-defined]
        assert "任务B完成" in payload.note
        assert "任务C完成" in payload.note

    async def test_deferred_notes_cleared_after_delivery(self):
        sched = _scheduler(
            [_wake("w1"), _wake("w2")],
            max_consecutive_wakes=1,
        )
        await sched.tick()
        assert sched.wake_budget_status("sess-1")["deferred"] == 1

        sched.reset_wake_budget("sess-1")
        sched.store.get_due_wakes = Mock(return_value=[_wake("w3")])
        await sched.tick()

        assert sched.wake_budget_status("sess-1")["deferred"] == 0

    async def test_zero_budget_defers_everything(self):
        sched = _scheduler([_wake()], max_consecutive_wakes=0)
        resumed = await sched.tick()

        assert resumed == 0
        sched._resumer_mock.assert_not_awaited()  # type: ignore[attr-defined]
        assert sched.wake_budget_status("sess-1")["deferred"] == 1


# ------------------------------------------------------------------ #
# 通知路由（followup vs inject）
# ------------------------------------------------------------------ #


class TestWakeRouting:
    async def test_injector_accept_injects_without_new_turn(self):
        injector = Mock(return_value=True)
        sched = _scheduler([_wake()], injector=injector)
        resumed = await sched.tick()

        assert resumed == 1
        injector.assert_called_once()
        sched._resumer_mock.assert_not_awaited()  # type: ignore[attr-defined]
        # 注入不消耗预算（没有另起回合）
        assert sched.wake_budget_status("sess-1")["used"] == 0

    async def test_injector_declines_falls_back_to_followup(self):
        injector = Mock(return_value=False)
        sched = _scheduler([_wake()], injector=injector)
        resumed = await sched.tick()

        assert resumed == 1
        sched._resumer_mock.assert_awaited_once()  # type: ignore[attr-defined]
        assert sched.wake_budget_status("sess-1")["used"] == 1

    async def test_async_injector_is_awaited(self):
        injector = AsyncMock(return_value=True)
        sched = _scheduler([_wake()], injector=injector)
        resumed = await sched.tick()

        assert resumed == 1
        injector.assert_awaited_once()
        sched._resumer_mock.assert_not_awaited()  # type: ignore[attr-defined]

    async def test_injector_exception_falls_back_to_followup(self):
        injector = Mock(side_effect=RuntimeError("boom"))
        sched = _scheduler([_wake()], injector=injector)
        resumed = await sched.tick()

        assert resumed == 1
        sched._resumer_mock.assert_awaited_once()  # type: ignore[attr-defined]

    async def test_without_injector_followup_is_used(self):
        sched = _scheduler([_wake()])
        resumed = await sched.tick()

        assert resumed == 1
        sched._resumer_mock.assert_awaited_once()  # type: ignore[attr-defined]

    async def test_inject_delivers_deferred_notes(self):
        sched = _scheduler(
            [_wake("w1", note="任务A完成"), _wake("w2", note="任务B完成")],
            injector=Mock(return_value=False),
            max_consecutive_wakes=1,
        )
        await sched.tick()
        assert sched.wake_budget_status("sess-1")["deferred"] == 1

        injector = Mock(return_value=True)
        sched.injector = injector
        sched.store.get_due_wakes = Mock(
            return_value=[_wake("w3", note="任务C完成")]
        )
        await sched.tick()

        payload = injector.call_args[0][0]
        assert "任务B完成" in payload.note
        assert "任务C完成" in payload.note
        assert sched.wake_budget_status("sess-1")["deferred"] == 0

    async def test_injector_receives_wake_object(self):
        injector = Mock(return_value=True)
        wake = _wake(note="做件事")
        sched = _scheduler([wake], injector=injector)
        await sched.tick()

        injector.assert_called_once_with(wake)


# ------------------------------------------------------------------ #
# 风暴窗口
# ------------------------------------------------------------------ #


class TestWakeStormWindow:
    async def test_budget_shared_inside_storm_window(self):
        sched = _scheduler([_wake("w1"), _wake("w2")], max_consecutive_wakes=1)
        delivered = await sched.tick()

        # 窗口内两条唤醒共享同一份预算 → 第二条降级暂存
        assert delivered == 1
        status = sched.wake_budget_status("sess-1")
        assert status["used"] == 1
        assert status["deferred"] == 1

    async def test_budget_recovers_after_storm_window(self, monkeypatch):
        monkeypatch.setattr(wake_scheduler_mod, "_WAKE_STORM_WINDOW_S", 600.0)
        sched = _scheduler([_wake("w1"), _wake("w2")], max_consecutive_wakes=1)
        await sched.tick()
        assert sched.wake_budget_status("sess-1")["deferred"] == 1

        # 模拟上一次唤醒发生在风暴窗口之前
        sched._last_wake_at["sess-1"] = time.monotonic() - 601.0
        sched.store.get_due_wakes = Mock(return_value=[_wake("w3")])
        delivered = await sched.tick()

        # 超窗 → 视为新一轮风暴 → 预算恢复 → 正常 followup
        assert delivered == 1
        assert sched._resumer_mock.await_count == 2  # type: ignore[attr-defined]
        assert sched.wake_budget_status("sess-1")["deferred"] == 0

    async def test_storm_window_reported_in_status(self):
        sched = _scheduler()
        status = sched.wake_budget_status("sess-1")
        assert status["storm_window_s"] == wake_scheduler_mod._WAKE_STORM_WINDOW_S


# ------------------------------------------------------------------ #
# 投递失败 / 超时：归还预算 + 暂存通知
# ------------------------------------------------------------------ #


class TestWakeDeliveryFailure:
    async def test_resumer_exception_refunds_budget_and_defers(self):
        sched = _scheduler([_wake(note="任务A完成")])
        sched.resumer = AsyncMock(side_effect=RuntimeError("boom"))
        delivered = await sched.tick()

        assert delivered == 0
        status = sched.wake_budget_status("sess-1")
        assert status["used"] == 0
        assert status["deferred"] == 1

    async def test_resumer_timeout_refunds_budget_and_defers(self, monkeypatch):
        monkeypatch.setattr(wake_scheduler_mod, "_WAKE_RESUMER_TIMEOUT_S", 0.05)
        sched = _scheduler([_wake(note="任务A完成")])

        async def _hang(payload: Wake) -> None:
            await asyncio.sleep(5)

        sched.resumer = _hang
        delivered = await sched.tick()

        assert delivered == 0
        status = sched.wake_budget_status("sess-1")
        assert status["used"] == 0
        assert status["deferred"] == 1

    async def test_failed_delivery_note_reaches_next_followup(self):
        sched = _scheduler([_wake("w1", note="任务A完成")])
        working_resumer = sched._resumer_mock  # type: ignore[attr-defined]
        sched.resumer = AsyncMock(side_effect=RuntimeError("boom"))
        await sched.tick()
        assert sched.wake_budget_status("sess-1")["deferred"] == 1

        # 失败的通知暂存 → 下一条 wake 合并送出
        sched.resumer = working_resumer
        sched.store.get_due_wakes = Mock(
            return_value=[_wake("w2", note="任务B完成")]
        )
        delivered = await sched.tick()

        assert delivered == 1
        payload = working_resumer.await_args[0][0]
        assert "任务A完成" in payload.note
        assert "任务B完成" in payload.note

    async def test_budget_reset_during_inflight_resumer_is_preserved(self):
        """H1: resumer 等待期间用户交互重置了预算 → 不得被写回覆盖。"""
        sched = _scheduler([_wake()])

        async def _resumer_with_reset(payload: Wake) -> None:
            sched.reset_wake_budget("sess-1")
            await asyncio.sleep(0)

        sched.resumer = _resumer_with_reset
        delivered = await sched.tick()

        assert delivered == 1
        assert sched.wake_budget_status("sess-1")["used"] == 0


# ------------------------------------------------------------------ #
# 暂存通知的取出 / 放回
# ------------------------------------------------------------------ #


class TestDeferredNoteTakeRestore:
    def test_take_deferred_notes_returns_and_clears(self):
        sched = _scheduler()
        sched._deferred_notes["sess-1"] = ["通知A", "通知B"]

        assert sched.take_deferred_notes("sess-1") == ["通知A", "通知B"]
        assert sched.take_deferred_notes("sess-1") == []

    def test_take_deferred_notes_isolated_per_session(self):
        sched = _scheduler()
        sched._deferred_notes["sess-a"] = ["通知A"]
        sched._deferred_notes["sess-b"] = ["通知B"]

        assert sched.take_deferred_notes("sess-a") == ["通知A"]
        assert sched.take_deferred_notes("sess-b") == ["通知B"]

    def test_restore_deferred_notes_puts_back(self):
        sched = _scheduler()
        sched.restore_deferred_notes("sess-1", ["通知A"])

        assert sched.wake_budget_status("sess-1")["deferred"] == 1
        assert sched.take_deferred_notes("sess-1") == ["通知A"]

    def test_restore_deferred_notes_is_noop_when_empty(self):
        sched = _scheduler()
        sched.restore_deferred_notes("sess-1", [])
        assert sched.wake_budget_status("sess-1")["deferred"] == 0

    def test_restore_deferred_notes_capped(self):
        sched = _scheduler()
        sched.restore_deferred_notes("sess-1", [f"通知{i}" for i in range(25)])
        assert sched.wake_budget_status("sess-1")["deferred"] == 20

    async def test_deferred_notes_capped_and_newest_kept(self):
        sched = _scheduler(
            [_wake(f"w{i}", note=f"通知{i}") for i in range(25)],
            max_consecutive_wakes=0,
        )
        await sched.tick()

        notes = sched.take_deferred_notes("sess-1")
        assert len(notes) == 20
        assert "通知24" in notes[-1]

    async def test_taken_notes_not_merged_into_next_wake(self):
        """H2: 用户回合取走暂存通知后，下一条 wake 不应再重复送出。"""
        sched = _scheduler(
            [_wake("w1", note="任务A完成"), _wake("w2", note="任务B完成")],
            max_consecutive_wakes=1,
        )
        await sched.tick()
        assert sched.wake_budget_status("sess-1")["deferred"] == 1

        taken = sched.take_deferred_notes("sess-1")
        assert len(taken) == 1
        assert "任务B完成" in taken[0]

        sched.reset_wake_budget("sess-1")
        sched.store.get_due_wakes = Mock(
            return_value=[_wake("w3", note="任务C完成")]
        )
        await sched.tick()

        payload = sched._resumer_mock.await_args[0][0]  # type: ignore[attr-defined]
        assert "任务B完成" not in payload.note
        assert "任务C完成" in payload.note


# ------------------------------------------------------------------ #
# 文案
# ------------------------------------------------------------------ #


class TestFormatWakeNote:
    def test_contains_kind_and_note(self):
        text = format_wake_note(_wake(kind=WakeKind.COMPLETION, note="导出完成"))
        assert "completion" in text
        assert "导出完成" in text

    def test_default_text_when_note_empty(self):
        text = format_wake_note(_wake(note=""))
        assert "继续之前挂起的任务" in text
