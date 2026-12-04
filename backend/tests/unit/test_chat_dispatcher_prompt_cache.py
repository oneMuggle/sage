"""ChatDispatcher 前缀缓存闸门接线测试（2026-12-04，智能体能力优化 M5）。

验证 ``prompt_cache_gate_enabled`` 开关在 dispatcher 侧的实际效果：

- 开启 → wave 内首个任务先跑完，其余随后并发（共享前缀被首个请求写入缓存）；
- 关闭 → 完全退回 ``asyncio.gather`` 全并发（事件序与闸门接入前一致）。
"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack
from typing import List
from unittest.mock import patch

import pytest

from backend.orchestration.chat_dispatcher import ChatDispatcher
from backend.orchestration.orch_settings import OrchSettings


class _FakeSageAgent:
    """记录并发数的假子代理。"""

    def __init__(self, results=("ok",), delay: float = 0.0):
        self.results = list(results)
        self.delay = delay
        self.calls = 0
        self.active = 0
        self.max_active = 0

    async def run_loop(self, messages, max_iterations=None, llm_config=None):
        from backend.core.legacy.agent_state import AgentEvent, AgentState

        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            content = self.results.pop(0) if self.results else "ok"
            yield AgentEvent(state=AgentState.DONE, content=content)
        finally:
            self.active -= 1


def _make_queue() -> asyncio.Queue:
    return asyncio.Queue(maxsize=0)


def _patch_subagents(fake):
    stack = ExitStack()
    stack.enter_context(
        patch("backend.orchestration.subagent_runner.SageAgent", return_value=fake)
    )
    return stack


def _statuses(queue: asyncio.Queue) -> List[str]:
    events = []
    while not queue.empty():
        event = queue.get_nowait()
        if event.get("state") == "task_status":
            events.append(event["status"])
    return events


@pytest.mark.asyncio()
async def test_gate_enabled_serializes_first_task():
    """闸门开启 → 首个任务独占执行（max_active=1），其余随后并发。"""
    queue = _make_queue()
    dispatcher = ChatDispatcher(stream_id="s1", entry_queue=queue, run_id="orch-gate")
    fake = _FakeSageAgent(results=["A", "B"], delay=0.02)

    with _patch_subagents(fake):
        await dispatcher.dispatch(
            [
                {"agent_id": "researcher", "goal": "搜集资料 A"},
                {"agent_id": "researcher", "goal": "搜集资料 B"},
            ]
        )

    statuses = _statuses(queue)
    # 闸门生效：running(done) 先于第二个 running
    assert statuses == ["queued", "queued", "running", "done", "running", "done"]
    # 首个任务期间其余未并发
    assert fake.max_active == 1


@pytest.mark.asyncio()
async def test_gate_disabled_keeps_full_parallel():
    """闸门关闭 → 全并发（事件序与接入前一致，max_active=2）。"""
    queue = _make_queue()
    dispatcher = ChatDispatcher(
        stream_id="s1",
        entry_queue=queue,
        run_id="orch-gate-off",
        settings=OrchSettings(prompt_cache_gate_enabled=False),
    )
    fake = _FakeSageAgent(results=["A", "B"], delay=0.02)

    with _patch_subagents(fake):
        await dispatcher.dispatch(
            [
                {"agent_id": "researcher", "goal": "搜集资料 A"},
                {"agent_id": "researcher", "goal": "搜集资料 B"},
            ]
        )

    statuses = _statuses(queue)
    assert statuses == ["queued", "queued", "running", "running", "done", "done"]
    assert fake.max_active == 2


@pytest.mark.asyncio()
async def test_gate_disabled_single_task_unaffected():
    """闸门关闭 + 单任务 → 正常完成（无额外约束）。"""
    queue = _make_queue()
    dispatcher = ChatDispatcher(
        stream_id="s1",
        entry_queue=queue,
        run_id="orch-gate-one",
        settings=OrchSettings(prompt_cache_gate_enabled=False),
    )
    fake = _FakeSageAgent(results=["only"])

    with _patch_subagents(fake):
        aggregated = await dispatcher.dispatch(
            [{"agent_id": "researcher", "goal": "单个任务"}]
        )

    assert "only" in aggregated
    assert _statuses(queue) == ["queued", "running", "done"]
