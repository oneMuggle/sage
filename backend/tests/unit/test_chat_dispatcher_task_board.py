"""P2-T：ChatDispatcher write-ahead claim / claim 冲突 / 终态释放测试。"""

from __future__ import annotations

import asyncio
import time
from contextlib import ExitStack
from unittest.mock import patch

import pytest

from backend.data.orch_run_repo import OrchRun, OrchRunRepository
from backend.data.orch_task_repo import OrchTaskRepository
from backend.orchestration.chat_dispatcher import ChatDispatcher
from backend.orchestration.orch_settings import OrchSettings
from backend.orchestration.task_board import TaskBoard

pytestmark = pytest.mark.unit

_DUMMY_PROFILE = {"system_prompt": "你是测试子 agent", "tools": []}


def _seed_run(run_id: str = "orch-tb") -> None:
    if OrchRunRepository().get(run_id) is None:
        OrchRunRepository().upsert(
            OrchRun(
                run_id=run_id,
                session_id="sess-tb",
                status="running",
                created_at=int(time.time() * 1000),
                plan_json='{"tasks": []}',
            )
        )


class _FakeAgent:
    """子代理替身：执行中记录 orch_tasks 行上的 claim 状态。"""

    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.calls = 0
        self.observed_claims: list = []

    async def run_loop(self, messages, max_iterations=None, llm_config=None):
        from backend.core.legacy.agent_state import AgentEvent, AgentState

        self.calls += 1
        row = OrchTaskRepository().get("orch-tb", "t1")
        self.observed_claims.append(row.claim_owner if row else None)
        if self.fail:
            raise RuntimeError("boom")
        yield AgentEvent(state=AgentState.DONE, content="done-result")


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


def _settings() -> OrchSettings:
    return OrchSettings(prompt_cache_gate_enabled=False, max_retries=0)


@pytest.mark.asyncio()
async def test_dispatch_writes_claim_while_running_and_releases_on_done():
    _seed_run()
    fake = _FakeAgent()
    dispatcher = ChatDispatcher(
        stream_id="s-tb",
        entry_queue=asyncio.Queue(),
        run_id="orch-tb",
        settings=_settings(),
    )
    with _patch_subagents(fake):
        await dispatcher.dispatch(
            [{"task_id": "t1", "agent_id": "researcher", "goal": "任务"}]
        )

    assert fake.calls == 1
    # 开跑前已落 claim（write-ahead），且 owner 属于该 dispatcher
    assert fake.observed_claims
    assert fake.observed_claims[0]
    assert fake.observed_claims[0].startswith("dispatcher:orch-tb:")
    row = OrchTaskRepository().get("orch-tb", "t1")
    assert row.status == "done"
    assert row.claim_owner is None
    assert row.claimed_at is None
    assert row.claim_expires_at is None


@pytest.mark.asyncio()
async def test_dispatch_claim_conflict_fails_task_without_running():
    _seed_run()
    repo = OrchTaskRepository()
    repo.upsert_state(
        task_id="t1",
        run_id="orch-tb",
        agent_id="researcher",
        goal="任务",
        status="queued",
    )
    board = TaskBoard(repo=repo)
    assert board.claim("orch-tb", "t1", "other-executor") is True

    fake = _FakeAgent()
    queue = asyncio.Queue()
    dispatcher = ChatDispatcher(
        stream_id="s-tb",
        entry_queue=queue,
        run_id="orch-tb",
        settings=_settings(),
    )
    with _patch_subagents(fake):
        aggregated = await dispatcher.dispatch(
            [{"task_id": "t1", "agent_id": "researcher", "goal": "任务"}]
        )

    assert fake.calls == 0
    assert "task_claim_conflict" in aggregated
    row = repo.get("orch-tb", "t1")
    assert row.status == "failed"
    assert "task_claim_conflict" in (row.error or "")
    # 冲突任务不得清掉其他执行者的 claim
    assert row.claim_owner == "other-executor"


@pytest.mark.asyncio()
async def test_dispatch_releases_claim_on_failed_task():
    _seed_run()
    fake = _FakeAgent(fail=True)
    dispatcher = ChatDispatcher(
        stream_id="s-tb",
        entry_queue=asyncio.Queue(),
        run_id="orch-tb",
        settings=_settings(),
    )
    with _patch_subagents(fake):
        aggregated = await dispatcher.dispatch(
            [{"task_id": "t1", "agent_id": "researcher", "goal": "任务"}]
        )

    assert "boom" in aggregated
    row = OrchTaskRepository().get("orch-tb", "t1")
    assert row.status == "failed"
    assert row.claim_owner is None
