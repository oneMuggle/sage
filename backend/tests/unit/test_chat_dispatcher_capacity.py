"""P2-R：ChatDispatcher 全局子代理容量/单 run 总数上限集成测试。"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack
from unittest.mock import patch

import pytest

from backend.orchestration.chat_dispatcher import ChatDispatcher
from backend.orchestration.orch_settings import OrchSettings
from backend.orchestration.subagent_capacity import (
    get_subagent_governor,
    reset_subagent_governor,
)

pytestmark = pytest.mark.unit

_DUMMY_PROFILE = {"system_prompt": "你是测试子 agent", "tools": []}


class _CountingAgent:
    """记录并发数的假子 agent（共享实例可跨 dispatcher 统计全局并发）。"""

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.calls = 0
        self.active = 0
        self.max_active = 0

    async def run_loop(self, messages, max_iterations=None, llm_config=None):
        from backend.core.legacy.agent_state import AgentEvent, AgentState

        self.calls += 1
        goal = messages[-1]["content"] if messages else ""
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield AgentEvent(state=AgentState.DONE, content=f"ok:{goal}")
        finally:
            self.active -= 1


def _patch_subagents(fake):
    stack = ExitStack()
    stack.enter_context(
        patch(
            "backend.orchestration.subagent_runner.get_enabled_agent",
            return_value=_DUMMY_PROFILE,
        )
    )
    stack.enter_context(
        patch("backend.orchestration.subagent_runner.SageAgent", return_value=fake)
    )
    return stack


@pytest.mark.asyncio()
async def test_dispatch_rejects_tasks_beyond_max_total_subagents_per_run():
    queue = asyncio.Queue()
    dispatcher = ChatDispatcher(
        stream_id="s1",
        entry_queue=queue,
        run_id="orch-cap-limit",
        settings=OrchSettings(max_total_subagents_per_run=2),
    )
    fake = _CountingAgent()

    with _patch_subagents(fake):
        aggregated = await dispatcher.dispatch(
            [
                {"agent_id": "researcher", "goal": "任务A"},
                {"agent_id": "researcher", "goal": "任务B"},
                {"agent_id": "researcher", "goal": "任务C"},
            ]
        )

    assert fake.calls == 2
    assert "ok:任务A" in aggregated
    assert "ok:任务B" in aggregated
    assert "ok:任务C" not in aggregated
    assert "subagent_limit_per_run" in aggregated

    events = []
    while not queue.empty():
        events.append(queue.get_nowait())
    status_events = [e for e in events if e.get("state") == "task_status"]
    failed = [e for e in status_events if e.get("status") == "failed"]
    assert len(failed) == 1
    assert failed[0]["task_id"] == "t3"
    assert "subagent_limit_per_run" in str(failed[0].get("error", ""))

    snap = get_subagent_governor().snapshot()
    assert snap["run_totals"]["orch-cap-limit"] == 2
    assert snap["denied_run_total"] == 1


@pytest.mark.asyncio()
async def test_dispatch_global_governor_caps_concurrency_across_dispatchers(monkeypatch):
    monkeypatch.setenv("SAGE_GLOBAL_MAX_CONCURRENT_SUBAGENTS", "2")
    reset_subagent_governor()
    fake = _CountingAgent(delay=0.02)
    settings = OrchSettings(
        max_concurrent_subagents=4,
        max_total_subagents_per_run=24,
        prompt_cache_gate_enabled=False,
    )
    disp_a = ChatDispatcher(
        stream_id="s-a",
        entry_queue=asyncio.Queue(),
        run_id="orch-cap-a",
        settings=settings,
    )
    disp_b = ChatDispatcher(
        stream_id="s-b",
        entry_queue=asyncio.Queue(),
        run_id="orch-cap-b",
        settings=settings,
    )
    tasks = [
        {"agent_id": "researcher", "goal": "任务1"},
        {"agent_id": "researcher", "goal": "任务2"},
    ]

    with _patch_subagents(fake):
        results = await asyncio.gather(
            disp_a.dispatch(tasks), disp_b.dispatch(tasks)
        )

    assert all("ok:任务" in str(r) for r in results)
    # 跨 dispatcher 全局并发被容量池限制在 2（而非各自信号量 4 叠加）
    assert fake.max_active <= 2
    snap = get_subagent_governor().snapshot()
    assert snap["peak_in_use"] <= 2
    assert snap["in_use"] == 0
    assert snap["run_totals"] == {"orch-cap-a": 2, "orch-cap-b": 2}
