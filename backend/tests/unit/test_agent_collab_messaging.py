"""Agent Hive P0：子代理对等消息（ask_peer / answer_peer / inbox / 名册）。

覆盖：
- ``AgentCollabMixin.ask_peer`` 回答回路、超时转 pending、迟到回答入 inbox；
- 目标终态 / 自问 / 未知任务 / 预算耗尽；
- ``_resolve_peer_asks_for_task`` 终态清理；
- ``drain_peer_inbox`` / ``peer_roster_text`` / ``build_collab_event``。
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import pytest

from backend.orchestration import agent_collab
from backend.orchestration.agent_collab import AgentCollabMixin, build_collab_event

pytestmark = pytest.mark.unit


class _State:
    """最小任务状态桩（ChatTaskState 鸭子形状）。"""

    def __init__(self, task_id: str, status: str = "running", goal: str = "调研任务") -> None:
        self.task_id = task_id
        self.agent_id = "researcher"
        self.goal = goal
        self.status = status


class _Host(AgentCollabMixin):
    """只挂 mixin 的最小宿主（不依赖 ChatDispatcher 构造）。"""

    def __init__(self, run_id: str = "orch-hive-p0-1") -> None:
        self.run_id = run_id
        self.session_id: Optional[str] = None
        self._states: Dict[str, _State] = {}


def _make_host(run_id: str = "orch-hive-p0-1") -> _Host:
    return _Host(run_id=run_id)


def _seed_state(
    host: _Host,
    task_id: str,
    status: str = "running",
    goal: str = "调研任务",
) -> _State:
    state = _State(task_id=task_id, status=status, goal=goal)
    host._states[task_id] = state
    return state


# ---------------------------------------------------------------------------
# ask_peer / answer_peer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_ask_peer_answer_roundtrip():
    d = _make_host()
    _seed_state(d, "t1")
    _seed_state(d, "t2")
    ask_task = asyncio.create_task(
        d.ask_peer("t1", "t2", "X 的取值？", timeout_s=5)
    )
    await asyncio.sleep(0)
    inbox = d.drain_peer_inbox("t2")
    assert len(inbox) == 1
    assert "ask_id=pa1" in inbox[0]
    assert "来自 t1" in inbox[0]
    assert "X 的取值？" in inbox[0]
    # inbox 已被 drain 清空
    assert d.drain_peer_inbox("t2") == []

    ack = d.answer_peer("t2", "pa1", "X=42")
    assert ack["success"] is True
    assert ack["delivered"] is True

    res = await ask_task
    assert res["success"] is True
    assert res["status"] == "answered"
    assert res["answer"] == "X=42"
    assert res["from"] == "t2"
    assert res["ask_id"] == "pa1"


@pytest.mark.asyncio()
async def test_ask_peer_timeout_then_late_answer_goes_to_inbox():
    d = _make_host()
    _seed_state(d, "t1")
    _seed_state(d, "t2")
    res = await d.ask_peer("t1", "t2", "慢问题", timeout_s=0.05)
    assert res["success"] is True
    assert res["status"] == "pending"
    assert res["ask_id"] == "pa1"
    d.drain_peer_inbox("t2")

    ack = d.answer_peer("t2", "pa1", "迟到回答")
    assert ack["success"] is True
    assert ack["delivered"] == "late_inbox"
    inbox = d.drain_peer_inbox("t1")
    assert len(inbox) == 1
    assert "迟到回答" in inbox[0]
    assert "来自 t2" in inbox[0]


@pytest.mark.asyncio()
async def test_late_answer_dropped_when_asker_terminal():
    d = _make_host()
    _seed_state(d, "t1")
    _seed_state(d, "t2")
    await d.ask_peer("t1", "t2", "会过时的问题", timeout_s=0.05)
    d._states["t1"].status = "done"
    ack = d.answer_peer("t2", "pa1", "来不及了")
    assert ack["success"] is True
    assert ack["delivered"] is False
    assert d.drain_peer_inbox("t1") == []


@pytest.mark.asyncio()
async def test_ask_peer_rejects_self_unknown_terminal_target():
    d = _make_host()
    _seed_state(d, "t1")
    _seed_state(d, "t2", status="done")

    res = await d.ask_peer("t1", "t1", "自问")
    assert res["success"] is False
    assert "self_ask" in res["error"]

    res = await d.ask_peer("t1", "t9", "未知目标")
    assert res["success"] is False
    assert "task_not_found" in res["error"]

    res = await d.ask_peer("t1", "t2", "目标已结束")
    assert res["success"] is True
    assert res["status"] == "unanswered"
    assert res["reason"] == "task_terminal"

    res = await d.ask_peer("t1", "t2", "   ")
    assert res["success"] is False
    assert res["error"] == "empty_question"

    res = await d.ask_peer("t1", "t2", "长" * 1001)
    assert res["success"] is False
    assert "question_too_long" in res["error"]


@pytest.mark.asyncio()
async def test_ask_peer_budget_exhausted(monkeypatch):
    monkeypatch.setattr(agent_collab, "MAX_PEER_ASKS_PER_RUN", 1)
    d = _make_host()
    _seed_state(d, "t1")
    _seed_state(d, "t2")

    ask_task = asyncio.create_task(d.ask_peer("t1", "t2", "第一问", timeout_s=5))
    await asyncio.sleep(0)
    d.answer_peer("t2", "pa1", "答")
    res1 = await ask_task
    assert res1["status"] == "answered"

    res2 = await d.ask_peer("t1", "t2", "第二问", timeout_s=5)
    assert res2["success"] is True
    assert res2["status"] == "budget_exhausted"


@pytest.mark.asyncio()
async def test_resolve_peer_asks_for_task_unblocks_asker():
    d = _make_host()
    _seed_state(d, "t1")
    _seed_state(d, "t2")
    ask_task = asyncio.create_task(d.ask_peer("t1", "t2", "悬而未决", timeout_s=5))
    await asyncio.sleep(0)
    assert d.drain_peer_inbox("t2")  # 提问文本已入目标 inbox

    d._resolve_peer_asks_for_task("t2", "done")
    res = await ask_task
    assert res["status"] == "unanswered"
    assert res["reason"] == "target_done"
    assert d.drain_peer_inbox("t2") == []


@pytest.mark.asyncio()
async def test_answer_peer_wrong_addressee_and_unknown():
    d = _make_host()
    _seed_state(d, "t1")
    _seed_state(d, "t2")
    _seed_state(d, "t3")

    res = d.answer_peer("t2", "pa404", "x")
    assert res["success"] is False
    assert "unknown_ask" in res["error"]

    ask_task = asyncio.create_task(d.ask_peer("t1", "t2", "定向问题", timeout_s=5))
    await asyncio.sleep(0)
    res = d.answer_peer("t3", "pa1", "越权回答")
    assert res["success"] is False
    assert "not_addressed" in res["error"]

    res = d.answer_peer("t2", "pa1", "   ")
    assert res["success"] is False
    assert res["error"] == "empty_answer"

    d.answer_peer("t2", "pa1", "正常回答")
    await ask_task


# ---------------------------------------------------------------------------
# 名册 / 事件纯函数
# ---------------------------------------------------------------------------


def test_roster_lists_siblings_only():
    d = _make_host()
    _seed_state(d, "t1", goal="结构盘点")
    _seed_state(d, "t2", status="queued", goal="主任务")
    _seed_state(d, "t3", status="done", goal="依赖治理")

    roster = d.peer_roster_text("t2")
    assert "同批子代理名册" in roster
    assert "- t1（researcher，running）：结构盘点" in roster
    assert "- t3（researcher，done）：依赖治理" in roster
    assert "- t2" not in roster

    d2 = _make_host("orch-hive-p0-2")
    _seed_state(d2, "t1")
    assert d2.peer_roster_text("t1") == ""


def test_build_collab_event_shape():
    evt = build_collab_event(
        run_id="orch-hive-p0-1",
        event_type="task.peer_message",
        task_id="t1",
        agent_id="researcher",
        payload={"ask_id": "pa1", "kind": "question"},
        producer_generation=3,
    )
    assert evt.run_id == "orch-hive-p0-1"
    assert evt.event_type == "task.peer_message"
    assert evt.producer == "chat-dispatcher"
    assert evt.producer_generation == 3
    assert evt.entity == {"task_id": "t1", "agent_id": "researcher"}
    assert evt.payload == {"ask_id": "pa1", "kind": "question"}
    assert evt.visibility == "user"


def test_peer_inbox_bounded_drops_oldest():
    d = _make_host()
    for i in range(agent_collab.PEER_INBOX_MAX_PER_TASK + 2):
        d._peer_enqueue("t2", f"msg-{i}")
    inbox = d.drain_peer_inbox("t2")
    assert len(inbox) == agent_collab.PEER_INBOX_MAX_PER_TASK
    assert inbox[0] == "msg-2"
    assert inbox[-1] == f"msg-{agent_collab.PEER_INBOX_MAX_PER_TASK + 1}"


# ---------------------------------------------------------------------------
# ChatDispatcher 接线（Task 6）：mixin 继承 + 终态 hook
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_dispatch_terminal_hook_resolves_pending_asks():
    """ChatDispatcher._run_one_inner finally → _resolve_peer_asks_for_task 接通。"""
    import time
    from unittest.mock import patch

    from backend.core.legacy.agent_state import AgentEvent, AgentState
    from backend.data.orch_run_repo import OrchRun, OrchRunRepository
    from backend.orchestration.agent_collab import PeerAsk
    from backend.orchestration.chat_dispatcher import ChatDispatcher
    from backend.orchestration.orch_settings import OrchSettings

    run_id = "orch-hive-p0-disp"
    if OrchRunRepository().get(run_id) is None:
        OrchRunRepository().upsert(
            OrchRun(
                run_id=run_id,
                session_id="sess-hive",
                status="running",
                created_at=int(time.time() * 1000),
                plan_json='{"tasks": []}',
            )
        )

    class _Q:
        def __init__(self) -> None:
            self.items: List[Any] = []

        def put_nowait(self, item: Any) -> None:
            self.items.append(item)

    class _FakeAgent:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def run_loop(self, messages, max_iterations=None, llm_config=None):
            yield AgentEvent(state=AgentState.DONE, content="完成")

    d = ChatDispatcher(
        stream_id="s1",
        entry_queue=_Q(),
        run_id=run_id,
        settings=OrchSettings(prompt_cache_gate_enabled=False, max_retries=0),
    )
    # 继承校验：真实 ChatDispatcher 具备协作混入方法
    assert callable(getattr(d, "ask_peer", None))
    assert callable(getattr(d, "block_task", None))

    fut = asyncio.get_running_loop().create_future()
    d._collab()["asks"]["pa1"] = PeerAsk(
        ask_id="pa1",
        run_id=run_id,
        from_task="t9",
        to_task="t1",
        question="悬而未决",
        future=fut,
        created_at=time.time(),
    )
    with patch(
        "backend.orchestration.subagent_runner.get_enabled_agent",
        return_value={"system_prompt": "p", "tools": []},
    ), patch("backend.orchestration.subagent_runner.SageAgent", _FakeAgent):
        await d.dispatch(
            [{"task_id": "t1", "agent_id": "researcher", "goal": "任务"}]
        )

    assert fut.done()
    assert fut.result() == {"status": "unanswered", "reason": "target_done"}
