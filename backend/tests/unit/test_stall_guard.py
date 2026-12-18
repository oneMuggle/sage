"""编排停滞分级守护单测（2026-12-18）：配置 / 分级阈值 / 等待挂起 / 退避 / 前台事件映射 / 看门狗。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from backend.orchestration import stall_guard
from backend.orchestration.stall_guard import (
    DEFAULT_BACKOFF,
    DEFAULT_IDLE_LIMIT_S,
    DEFAULT_IN_TOOL_LIMIT_S,
    ENV_BACKOFF,
    ENV_GUARD,
    ENV_IDLE_S,
    ENV_IN_TOOL_S,
    ENV_MAX_REMINDERS,
    ForegroundStallWatch,
    StallConfig,
    StallTracker,
    StallVerdict,
    clear_approval_watches,
    register_approval_watch,
    resolve_approval_watch,
    stall_abort_error_if_applicable,
    stall_abort_error_message,
    watch_stall,
)

pytestmark = pytest.mark.unit


class _Clock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def _config(**overrides) -> StallConfig:
    defaults = {
        "enabled": True,
        "idle_limit_s": 450.0,
        "in_tool_limit_s": 1200.0,
        "poll_interval_s": 5.0,
        "max_reminders": 3,
        "backoff": 2.0,
    }
    defaults.update(overrides)
    return StallConfig(**defaults)


class TestStallConfig:
    def test_defaults(self, monkeypatch):
        for name in (
            ENV_GUARD,
            ENV_IDLE_S,
            ENV_IN_TOOL_S,
            stall_guard.ENV_POLL_S,
            ENV_MAX_REMINDERS,
            ENV_BACKOFF,
        ):
            monkeypatch.delenv(name, raising=False)
        cfg = StallConfig.from_env()
        assert cfg.enabled is True
        assert cfg.idle_limit_s == DEFAULT_IDLE_LIMIT_S == 450.0
        assert cfg.in_tool_limit_s == DEFAULT_IN_TOOL_LIMIT_S == 1200.0
        assert cfg.backoff == DEFAULT_BACKOFF == 2.0
        assert cfg.max_reminders == 3

    def test_env_overrides(self, monkeypatch):
        monkeypatch.setenv(ENV_GUARD, "0")
        monkeypatch.setenv(ENV_IDLE_S, "12.5")
        monkeypatch.setenv(ENV_IN_TOOL_S, "30")
        monkeypatch.setenv(stall_guard.ENV_POLL_S, "0.5")
        monkeypatch.setenv(ENV_MAX_REMINDERS, "5")
        monkeypatch.setenv(ENV_BACKOFF, "3")
        cfg = StallConfig.from_env()
        assert cfg.enabled is False
        assert cfg.idle_limit_s == 12.5
        assert cfg.in_tool_limit_s == 30.0
        assert cfg.poll_interval_s == 0.5
        assert cfg.max_reminders == 5
        assert cfg.backoff == 3.0

    def test_invalid_env_falls_back_to_defaults(self, monkeypatch):
        monkeypatch.setenv(ENV_IDLE_S, "not-a-number")
        monkeypatch.setenv(ENV_IN_TOOL_S, "0")
        monkeypatch.setenv(ENV_MAX_REMINDERS, "abc")
        cfg = StallConfig.from_env()
        assert cfg.idle_limit_s == DEFAULT_IDLE_LIMIT_S
        assert cfg.in_tool_limit_s == DEFAULT_IN_TOOL_LIMIT_S
        assert cfg.max_reminders == 3


class TestStallTracker:
    def test_idle_trip_at_450s(self):
        clock = _Clock()
        tracker = StallTracker(_config(), now_fn=clock)
        clock.advance(449.0)
        assert tracker.poll() is None
        clock.advance(1.0)
        verdict = tracker.poll()
        assert verdict is not None
        assert verdict.tier == "idle"
        assert verdict.threshold_s == 450.0
        assert verdict.ordinal == 1
        # 同一时刻不重复发
        assert tracker.poll() is None

    def test_in_tool_uses_higher_threshold(self):
        clock = _Clock()
        tracker = StallTracker(_config(), now_fn=clock)
        tracker.set_state(in_tool=True, waiting=False)
        clock.advance(600.0)  # 超过 idle 450 但未到 in-tool 1200
        assert tracker.poll() is None
        clock.advance(600.0)
        verdict = tracker.poll()
        assert verdict is not None
        assert verdict.tier == "in_tool"
        assert verdict.threshold_s == 1200.0
        assert verdict.ordinal == 1

    def test_backoff_reminders_and_cap(self):
        clock = _Clock()
        tracker = StallTracker(_config(), now_fn=clock)
        clock.advance(450.0)
        v1 = tracker.poll()
        assert v1 is not None
        assert v1.ordinal == 1
        clock.advance(449.0)  # 899s：未到第 2 次（900s）
        assert tracker.poll() is None
        clock.advance(1.0)  # 900s
        v2 = tracker.poll()
        assert v2 is not None
        assert v2.ordinal == 2
        clock.advance(899.0)  # 1799s：未到第 3 次（1800s）
        assert tracker.poll() is None
        clock.advance(1.0)  # 1800s
        v3 = tracker.poll()
        assert v3 is not None
        assert v3.ordinal == 3
        clock.advance(10_000.0)  # 超过 max_reminders=3 后不再发
        assert tracker.poll() is None
        assert tracker.ordinal == 3

    def test_touch_resets_stall_segment(self):
        clock = _Clock()
        tracker = StallTracker(_config(), now_fn=clock)
        clock.advance(450.0)
        assert tracker.poll() is not None
        clock.advance(10.0)
        assert tracker.touch() is True
        assert tracker.ordinal == 0
        clock.advance(449.0)
        assert tracker.poll() is None
        clock.advance(1.0)
        v = tracker.poll()
        assert v is not None
        assert v.ordinal == 1

    def test_touch_without_stall_returns_false(self):
        tracker = StallTracker(_config(), now_fn=_Clock())
        assert tracker.touch() is False

    def test_waiting_suspends_clock(self):
        clock = _Clock()
        tracker = StallTracker(_config(), now_fn=clock)
        clock.advance(100.0)
        tracker.set_state(in_tool=False, waiting=True)
        clock.advance(10_000.0)
        assert tracker.poll() is None  # 等待期间不计停滞
        tracker.set_state(in_tool=False, waiting=False)
        clock.advance(449.0)
        assert tracker.poll() is None
        clock.advance(1.0)
        assert tracker.poll() is not None

    def test_disabled_config_never_trips(self):
        clock = _Clock()
        tracker = StallTracker(_config(enabled=False), now_fn=clock)
        clock.advance(100_000.0)
        assert tracker.poll() is None

    def test_tier_switch_restarts_stall_ordinal(self):
        clock = _Clock()
        tracker = StallTracker(_config(), now_fn=clock)
        clock.advance(450.0)
        assert tracker.poll() is not None  # idle 第 1 次
        tracker.set_state(in_tool=True, waiting=False)
        clock.advance(750.0)  # 总静默 1200s，in_tool 阈值刚好达到
        verdict = tracker.poll()
        assert verdict is not None
        assert verdict.tier == "in_tool"
        assert verdict.ordinal == 1


class TestStallVerdictTexts:
    def test_payload_and_summary(self):
        verdict = StallVerdict(
            tier="idle", quiet_s=455.0, threshold_s=450.0, ordinal=1, max_reminders=3
        )
        assert verdict.to_payload() == {
            "tier": "idle",
            "quiet_s": 455,
            "threshold_s": 450,
            "ordinal": 1,
            "max_reminders": 3,
        }
        assert "等待模型" in verdict.summary_text()
        assert "455" in verdict.summary_text()

    def test_abort_error_message(self):
        verdict = StallVerdict(
            tier="in_tool", quiet_s=1200.0, threshold_s=1200.0, ordinal=1, max_reminders=3
        )
        msg = stall_abort_error_message(verdict)
        assert msg.startswith("stall_timeout:")
        assert "工具执行" in msg
        assert "1200" in msg


def _evt(state: str, **attrs):
    return SimpleNamespace(state=SimpleNamespace(value=state), **attrs)


class TestForegroundStallWatch:
    def test_acting_switches_to_in_tool_and_observing_clears(self):
        clock = _Clock()
        watch = ForegroundStallWatch(_config(), now_fn=clock)
        watch.on_event(_evt("acting", tool_call=SimpleNamespace(id="c1", name="bash")))
        assert watch.tracker.in_tool is True
        clock.advance(600.0)
        assert watch.poll() is None
        clock.advance(600.0)
        verdict = watch.poll()
        assert verdict is not None
        assert verdict.tier == "in_tool"
        # observing 完成工具 → 回到 idle 阈值（并随事件 touch）
        watch.on_event(_evt("observing", tool_result=SimpleNamespace(tool_call_id="c1")))
        assert watch.tracker.in_tool is False
        clock.advance(450.0)
        verdict2 = watch.poll()
        assert verdict2 is not None
        assert verdict2.tier == "idle"

    def test_parallel_tools_keep_in_tool_until_all_done(self):
        clock = _Clock()
        watch = ForegroundStallWatch(_config(), now_fn=clock)
        watch.on_event(_evt("acting", tool_call=SimpleNamespace(id="a", name="grep")))
        watch.on_event(_evt("acting", tool_call=SimpleNamespace(id="b", name="read")))
        watch.on_event(_evt("observing", tool_result=SimpleNamespace(tool_call_id="a")))
        assert watch.tracker.in_tool is True
        watch.on_event(_evt("observing", tool_result=SimpleNamespace(tool_call_id="b")))
        assert watch.tracker.in_tool is False

    def test_missing_tool_ids_fall_back(self):
        watch = ForegroundStallWatch(_config(), now_fn=_Clock())
        watch.on_event(_evt("acting", tool_call=None))
        assert watch.tracker.in_tool is True
        watch.on_event(_evt("observing", tool_result=None))
        assert watch.tracker.in_tool is False

    def test_waiting_states_suspend_and_resume(self):
        clock = _Clock()
        watch = ForegroundStallWatch(_config(), now_fn=clock)
        watch.on_event(_evt("permission_request"))
        assert watch.tracker.waiting is True
        clock.advance(5000.0)
        assert watch.poll() is None
        watch.on_event(_evt("acting", tool_call=SimpleNamespace(id="c1", name="write")))
        assert watch.tracker.waiting is False
        clock.advance(1200.0)
        assert watch.poll() is not None

    def test_question_state_suspends(self):
        clock = _Clock()
        watch = ForegroundStallWatch(_config(), now_fn=clock)
        watch.on_event(_evt("ask_user_question"))
        assert watch.tracker.waiting is True
        clock.advance(5000.0)
        assert watch.poll() is None

    def test_content_delta_counts_as_progress(self):
        clock = _Clock()
        watch = ForegroundStallWatch(_config(), now_fn=clock)
        clock.advance(400.0)
        watch.on_event(_evt("content_delta", content="x"))
        clock.advance(449.0)
        assert watch.poll() is None
        clock.advance(1.0)
        assert watch.poll() is not None

    def test_malformed_event_never_raises(self):
        watch = ForegroundStallWatch(_config(), now_fn=_Clock())
        watch.on_event(object())


class TestApprovalWaitClearing:
    def test_approval_resolved_clears_waiting_and_restores_in_tool(self):
        clear_approval_watches()
        clock = _Clock()
        watch = ForegroundStallWatch(_config(), now_fn=clock)
        # 审批前工具已发出 ACTING（pending 集合保留），随后请求审批挂起
        watch.on_event(_evt("acting", tool_call=SimpleNamespace(id="c1", name="bash")))
        watch.on_event(
            _evt(
                "permission_request",
                permission_request={"request_id": "req-1", "tool_name": "bash"},
            )
        )
        assert watch.tracker.waiting is True
        assert watch.tracker.in_tool is True
        # 审批通过（无后续事件）：路由回调显式清等待态 → 回到 in-tool 计时
        resolve_approval_watch("req-1")
        assert watch.tracker.waiting is False
        assert watch.tracker.in_tool is True
        clock.advance(1200.0)
        verdict = watch.poll()
        assert verdict is not None
        assert verdict.tier == "in_tool"

    def test_resolve_unknown_request_is_noop(self):
        clear_approval_watches()
        resolve_approval_watch("missing")  # 不抛

    def test_registry_caps_and_clears(self):
        clear_approval_watches()
        watch = ForegroundStallWatch(_config(), now_fn=_Clock())
        for i in range(80):
            register_approval_watch(f"r-{i}", watch)
            register_approval_watch("", watch)  # 空 id 忽略
        resolve_approval_watch("r-79")  # 最新在表内
        clear_approval_watches()
        resolve_approval_watch("r-78")  # 已清空，静默


class TestStallAbortErrorIfApplicable:
    def test_no_verdict_returns_none(self):
        assert stall_abort_error_if_applicable("interrupted by user", None) is None

    def test_interrupted_or_empty_error_rewrites(self):
        verdict = StallVerdict(
            tier="idle", quiet_s=451.0, threshold_s=450.0, ordinal=1, max_reminders=3
        )
        msg = stall_abort_error_if_applicable("interrupted by user", verdict)
        assert msg is not None
        assert msg.startswith("stall_timeout:")
        assert stall_abort_error_if_applicable(None, verdict) is not None
        assert stall_abort_error_if_applicable("", verdict) is not None

    def test_unrelated_error_kept(self):
        verdict = StallVerdict(
            tier="idle", quiet_s=451.0, threshold_s=450.0, ordinal=1, max_reminders=3
        )
        assert stall_abort_error_if_applicable("network down", verdict) is None


class TestWatchStall:
    @pytest.mark.asyncio()
    async def test_stop_after_first_fires_callback(self):
        config = _config(idle_limit_s=0.01, in_tool_limit_s=0.02, poll_interval_s=0.005)
        tracker = StallTracker(config)
        verdicts: list = []
        await asyncio.wait_for(
            watch_stall(
                tracker,
                lambda v: verdicts.append(v),
                poll_interval_s=0.005,
                stop_after_first=True,
            ),
            timeout=1.0,
        )
        assert len(verdicts) == 1
        assert verdicts[0].tier == "idle"

    @pytest.mark.asyncio()
    async def test_pre_poll_true_skips_verdict_and_touches(self):
        config = _config(idle_limit_s=0.01, in_tool_limit_s=0.02, poll_interval_s=0.005)
        tracker = StallTracker(config)
        verdicts: list = []
        task = asyncio.create_task(
            watch_stall(
                tracker,
                lambda v: verdicts.append(v),
                poll_interval_s=0.005,
                stop_after_first=True,
                pre_poll=lambda: True,  # 模拟暂停态
            )
        )
        await asyncio.sleep(0.06)
        assert verdicts == []
        task.cancel()
        await task

    @pytest.mark.asyncio()
    async def test_callback_exception_does_not_kill_watchdog(self):
        config = _config(idle_limit_s=0.01, in_tool_limit_s=0.02, poll_interval_s=0.005)
        tracker = StallTracker(config)
        calls = {"n": 0}

        def _boom(_v):
            calls["n"] += 1
            raise RuntimeError("boom")

        task = asyncio.create_task(
            watch_stall(
                tracker,
                _boom,
                poll_interval_s=0.005,
                stop_after_first=True,
            )
        )
        await asyncio.wait_for(task, timeout=1.0)
        assert calls["n"] == 1

    @pytest.mark.asyncio()
    async def test_async_callback_awaited_and_cancel_clean(self):
        config = _config(idle_limit_s=0.01, in_tool_limit_s=0.02, poll_interval_s=0.005)
        tracker = StallTracker(config)
        seen: list = []

        async def _on_verdict(v):
            seen.append(v)
            tracker.touch()  # 恢复活动，避免退避提醒连发

        task = asyncio.create_task(
            watch_stall(tracker, _on_verdict, poll_interval_s=0.005)
        )
        await asyncio.sleep(0.05)
        task.cancel()
        await task
        assert len(seen) >= 1
