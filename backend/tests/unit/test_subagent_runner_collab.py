"""Agent Hive P0：SubagentRunner 协作接线（peer_messenger → wire + inbox）。

覆盖：
- ``peer_messenger`` 注入：4 工具注册 + 白名单 + COLLAB_DIRECTIVE + 名册；
- 启动前 inbox 投递（``deliver_pending_context`` 的 peer drain）；
- ``peer_messenger=None`` 时与旧版逐字一致（report 行为不变）；
- ``deliver_pending_context`` 直接单测（repo 缺失也 drain inbox）。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest

from backend.core.legacy.agent_state import AgentEvent, AgentState
from backend.orchestration.agent_collab import deliver_pending_context
from backend.orchestration.subagent_messaging import REPORT_DIRECTIVE, REPORT_TOOL_NAME
from backend.tools.collab_tools import COLLAB_DIRECTIVE, COLLAB_TOOL_NAMES

pytestmark = pytest.mark.unit


class _Registry:
    def __init__(self, names: List[str]) -> None:
        self._names = list(names)
        self.registered: List[Any] = []

    def register(self, tool: Any) -> None:
        self.registered.append(tool)
        self._names.append(tool.name)

    def get(self, name: str) -> Any:
        return object() if name in self._names else None


class _FakeMessenger:
    def __init__(self, inbox: Optional[List[str]] = None) -> None:
        self.inbox = list(inbox or [])
        self.drained: List[str] = []

    def peer_roster_text(self, task_id: str) -> str:
        return (
            "【同批子代理名册（ask_peer(to_task_id=...) 可直接提问）】\n"
            "- t2（writer，running）：写报告"
        )

    def drain_peer_inbox(self, task_id: str) -> List[str]:
        self.drained.append(task_id)
        items, self.inbox = self.inbox, []
        return items

    async def ask_peer(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"success": True}

    def answer_peer(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"success": True}

    def block_task(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"success": True}

    def escalate_task(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"success": True}


def _make_task(goal: str = "调研 X"):
    from backend.orchestration.models import Task

    return Task(
        task_id="task-t1",
        name="T1",
        description=goal,
        parameters={"goal": goal},
    )


@pytest.mark.asyncio()
async def test_runner_wires_collab_tools_and_injects_inbox():
    from backend.orchestration.subagent_runner import SubagentRunner

    captured: Dict[str, Any] = {}

    class _Child:
        def __init__(self, agent_id=None, policy=None):
            self.profile = {"system_prompt": "p", "tools": ["web_search"]}
            self.tool_registry = _Registry(["web_search", REPORT_TOOL_NAME])

        async def run_loop(self, messages, max_iterations=None, llm_config=None):
            captured["profile_tools"] = list(self.profile["tools"])
            captured["user"] = next(
                m["content"]
                for m in messages
                if isinstance(m, dict)
                and str(m.get("content", "")).startswith("调研 X")
            )
            captured["messages_snapshot"] = list(messages)
            captured["registered"] = [t.name for t in self.tool_registry.registered]
            yield AgentEvent(state=AgentState.DONE, content="done")

    messenger = _FakeMessenger(
        inbox=["【对等子代理提问 · ask_id=pa1 · 来自 t2】\nY 是多少？"]
    )
    with patch(
        "backend.orchestration.subagent_runner.get_enabled_agent",
        return_value={"system_prompt": "p", "tools": ["web_search"]},
    ), patch("backend.orchestration.subagent_runner.SageAgent", _Child):
        runner = SubagentRunner(context_task_id="t1", peer_messenger=messenger)
        result = await runner(_make_task("调研 X"), "researcher")

    assert result["status"] == "succeeded"
    assert set(captured["registered"]) == set(COLLAB_TOOL_NAMES)
    for name in COLLAB_TOOL_NAMES:
        assert name in captured["profile_tools"]
    assert captured["user"].startswith("调研 X")
    assert COLLAB_DIRECTIVE in captured["user"]
    assert "同批子代理名册" in captured["user"]
    # 启动前 inbox 投递：提问文本进入 messages（user role）
    contents = [
        m["content"]
        for m in captured["messages_snapshot"]
        if isinstance(m, dict) and m.get("role") == "user"
    ]
    assert any("ask_id=pa1" in c and "Y 是多少" in c for c in contents)
    assert messenger.drained == ["t1"]


@pytest.mark.asyncio()
async def test_runner_without_messenger_keeps_old_behavior():
    from backend.orchestration.subagent_runner import SubagentRunner

    captured: Dict[str, Any] = {}

    class _Child:
        def __init__(self, agent_id=None, policy=None):
            self.profile = {"system_prompt": "p", "tools": ["web_search"]}
            self.tool_registry = _Registry(["web_search", REPORT_TOOL_NAME])

        async def run_loop(self, messages, max_iterations=None, llm_config=None):
            captured["profile_tools"] = list(self.profile["tools"])
            captured["user"] = messages[-1]["content"]
            captured["registered"] = [t.name for t in self.tool_registry.registered]
            yield AgentEvent(state=AgentState.DONE, content="done")

    with patch(
        "backend.orchestration.subagent_runner.get_enabled_agent",
        return_value={"system_prompt": "p", "tools": ["web_search"]},
    ), patch("backend.orchestration.subagent_runner.SageAgent", _Child):
        runner = SubagentRunner()
        await runner(_make_task("调研 X"), "researcher")

    assert captured["registered"] == []
    assert captured["user"] == "调研 X" + REPORT_DIRECTIVE
    assert COLLAB_DIRECTIVE not in captured["user"]


def test_deliver_pending_context_drains_peer_inbox_without_repo():
    messages: List[Dict[str, Any]] = []
    messenger = _FakeMessenger(inbox=["peer-msg-1", "peer-msg-2"])
    deliver_pending_context(None, "t1", "orch-1", messages, messenger=messenger)
    assert [m["content"] for m in messages] == ["peer-msg-1", "peer-msg-2"]
    assert all(m["role"] == "user" for m in messages)
    assert messenger.drained == ["t1"]


def test_deliver_pending_context_steering_and_peer_inbox():
    class _Msg:
        context_id = "ctx-1"
        message_type = "additional_context"
        content_redacted = "补充要求：只看 backend"

    class _Repo:
        def __init__(self):
            self.delivered: List[str] = []

        def list_pending(self, task_id, apply_mode=None, run_id=None):
            assert task_id == "t1"
            assert apply_mode == "next_boundary"
            assert run_id == "orch-1"
            return [_Msg()]

        def mark_delivered(self, context_id):
            self.delivered.append(context_id)
            return True

    repo = _Repo()
    messages: List[Dict[str, Any]] = []
    messenger = _FakeMessenger(inbox=["peer-msg"])
    deliver_pending_context(repo, "t1", "orch-1", messages, messenger=messenger)

    assert len(messages) == 2
    assert messages[0]["content"].startswith("【父代理/用户补充 · additional_context】")
    assert "补充要求：只看 backend" in messages[0]["content"]
    assert messages[1]["content"] == "peer-msg"
    assert repo.delivered == ["ctx-1"]
