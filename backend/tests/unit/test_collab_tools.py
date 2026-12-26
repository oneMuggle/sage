"""Agent Hive P0：子代理协作工具层（collab_tools）。

覆盖：
- 4 个工具 schema / 参数映射 / 错误映射；
- ``AskPeerTool.execute`` 走协程路径（``select_tool_execution``）；
- ``wire_child_collab``：report 旧行为保持、4 工具注册 + 白名单、指令 + 名册、
  幂等、防御降级。
"""

from __future__ import annotations

import inspect
from typing import Any, Dict, List, Optional

import pytest

from backend.core.legacy.tool_dispatch import select_tool_execution
from backend.orchestration.subagent_messaging import REPORT_DIRECTIVE
from backend.tools.collab_tools import (
    COLLAB_DIRECTIVE,
    COLLAB_TOOL_NAMES,
    AnswerPeerTool,
    AskPeerTool,
    EscalateTool,
    TaskBlockTool,
    ensure_tools_visible,
    wire_child_collab,
)

pytestmark = pytest.mark.unit


class _RecordingMessenger:
    def __init__(
        self,
        ask_result: Optional[Dict[str, Any]] = None,
        answer_result: Optional[Dict[str, Any]] = None,
        block_result: Optional[Dict[str, Any]] = None,
        escalate_result: Optional[Dict[str, Any]] = None,
        roster: str = "",
    ) -> None:
        self.ask_result = ask_result or {"success": True, "status": "answered", "answer": "42"}
        self.answer_result = answer_result or {"success": True, "delivered": True}
        self.block_result = block_result or {"success": True, "occurrence": 1}
        self.escalate_result = escalate_result or {"success": True, "status": "escalated", "remaining": 2}
        self.roster = roster
        self.calls: List[tuple] = []

    async def ask_peer(self, from_task, to_task, question, timeout_s=None):
        self.calls.append(("ask_peer", from_task, to_task, question, timeout_s))
        return self.ask_result

    def answer_peer(self, answerer_task, ask_id, answer):
        self.calls.append(("answer_peer", answerer_task, ask_id, answer))
        return self.answer_result

    def block_task(self, task_id, kind, reason):
        self.calls.append(("block_task", task_id, kind, reason))
        return self.block_result

    def escalate_task(self, task_id, question, options=None):
        self.calls.append(("escalate_task", task_id, question, options))
        return self.escalate_result

    def peer_roster_text(self, task_id):
        return self.roster


# ---------------------------------------------------------------------------
# schema / 委托
# ---------------------------------------------------------------------------


def test_tool_schemas():
    m = _RecordingMessenger()
    assert AskPeerTool(m, "t1").name == "ask_peer"
    assert AnswerPeerTool(m, "t1").name == "answer_peer"
    assert TaskBlockTool(m, "t1").name == "task_block"
    assert EscalateTool(m, "t1").name == "escalate"

    block_params = TaskBlockTool(m, "t1").schema.parameters
    assert block_params["properties"]["kind"]["enum"] == [
        "dependency",
        "needs_input",
        "capability",
        "transient",
    ]
    assert block_params["required"] == ["kind", "reason"]

    ask_params = AskPeerTool(m, "t1").schema.parameters
    assert ask_params["required"] == ["to_task_id", "question"]


@pytest.mark.asyncio()
async def test_ask_peer_tool_delegates():
    m = _RecordingMessenger()
    tool = AskPeerTool(m, "t1")
    res = await tool.execute(to_task_id="t2", question="X 呢？", timeout_secs=10)
    assert res.success is True
    assert res.content["answer"] == "42"
    assert m.calls == [("ask_peer", "t1", "t2", "X 呢？", 10.0)]

    res = await tool.execute(to_task_id=" ", question="q")
    assert res.success is False
    assert res.error == "to_task_id 不可为空"
    res = await tool.execute(to_task_id="t2", question="  ")
    assert res.success is False
    assert res.error == "question 不可为空"


def test_answer_block_escalate_delegate_and_error_mapping():
    m = _RecordingMessenger(answer_result={"success": False, "error": "unknown_ask: xx"})
    res = AnswerPeerTool(m, "t2").execute(ask_id="pa1", answer="好")
    assert res.success is False
    assert "unknown_ask" in res.error
    assert m.calls[-1] == ("answer_peer", "t2", "pa1", "好")

    m2 = _RecordingMessenger()
    res = TaskBlockTool(m2, "t1").execute(kind="capability", reason="读不到仓库")
    assert res.success is True
    assert res.content["occurrence"] == 1
    assert m2.calls[-1] == ("block_task", "t1", "capability", "读不到仓库")

    res = TaskBlockTool(m2, "t1").execute(kind="capability", reason="  ")
    assert res.success is False
    assert res.error == "reason 不可为空"

    res = EscalateTool(m2, "t1").execute(question="选哪个？", options=["A", 7, None])
    assert res.success is True
    assert res.content["status"] == "escalated"
    assert m2.calls[-1] == ("escalate_task", "t1", "选哪个？", ["A", "7"])

    res = EscalateTool(m2, "t1").execute(question="  ")
    assert res.success is False
    assert res.error == "question 不可为空"


@pytest.mark.asyncio()
async def test_ask_peer_execute_takes_async_execution_path():
    m = _RecordingMessenger()
    tool = AskPeerTool(m, "t1")
    assert inspect.iscoroutinefunction(AskPeerTool.execute) is True

    coro, direct, is_direct = select_tool_execution(
        tool, "ask_peer", {"to_task_id": "t2", "question": "q"}
    )
    assert direct is None
    assert is_direct is False
    res = await coro
    assert res.success is True


# ---------------------------------------------------------------------------
# wire_child_collab
# ---------------------------------------------------------------------------


class _FakeRegistry:
    def __init__(self, names: tuple) -> None:
        self._tools: Dict[str, Any] = {n: object() for n in names}

    def register(self, tool: Any) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Any:
        return self._tools.get(name)


class _FakeChild:
    def __init__(self, names: tuple = ("report",), profile_tools: Any = ("read_file",)) -> None:
        self.tool_registry = _FakeRegistry(names)
        self.profile: Dict[str, Any] = {
            "tools": list(profile_tools) if profile_tools is not None else None
        }


def test_wire_without_messenger_keeps_report_behavior():
    child = _FakeChild()
    out = wire_child_collab(child, "BASE", None, "t1")
    assert out == "BASE" + REPORT_DIRECTIVE
    # 无 report 工具 → prompt 原样（等价旧行为）
    child2 = _FakeChild(names=())
    assert wire_child_collab(child2, "BASE", None, "t1") == "BASE"


def test_wire_with_messenger_registers_tools_and_injects_directive():
    child = _FakeChild()
    m = _RecordingMessenger(
        roster=(
            "【同批子代理名册（ask_peer(to_task_id=...) 可直接提问）】\n"
            "- t2（writer，running）：写报告"
        )
    )
    out = wire_child_collab(child, "BASE", m, "t1")

    for name in COLLAB_TOOL_NAMES:
        assert child.tool_registry.get(name) is not None
        assert name in child.profile["tools"]
    assert out.startswith("BASE" + REPORT_DIRECTIVE)
    assert COLLAB_DIRECTIVE in out
    assert "【同批子代理名册" in out
    assert "- t2（writer，running）：写报告" in out


def test_wire_idempotent_profile_tools_and_empty_roster():
    child = _FakeChild()
    m = _RecordingMessenger(roster="")
    out1 = wire_child_collab(child, "BASE", m, "t1")
    out2 = wire_child_collab(child, "BASE", m, "t1")
    assert out1 == out2
    assert COLLAB_DIRECTIVE in out1
    assert "同批子代理名册" not in out1
    for name in COLLAB_TOOL_NAMES:
        assert child.profile["tools"].count(name) == 1


def test_wire_defense_without_registry():
    class _NoReg:
        profile = {"tools": None}

    assert wire_child_collab(_NoReg(), "BASE", _RecordingMessenger(), "t1") == "BASE"


def test_wire_register_failure_falls_back_to_report_only():
    class _BoomRegistry(_FakeRegistry):
        def register(self, tool):
            if tool.name != "report":
                raise RuntimeError("boom")
            super().register(tool)

    class _Child:
        def __init__(self):
            self.tool_registry = _BoomRegistry(("report",))
            self.profile = {"tools": ["read_file"]}

    out = wire_child_collab(_Child(), "BASE", _RecordingMessenger(), "t1")
    assert out == "BASE" + REPORT_DIRECTIVE
    assert COLLAB_DIRECTIVE not in out


def test_ensure_tools_visible_generic():
    child = _FakeChild(names=("ask_peer", "answer_peer", "task_block", "escalate"))
    assert ensure_tools_visible(child, COLLAB_TOOL_NAMES) is True
    assert set(COLLAB_TOOL_NAMES) <= set(child.profile["tools"])
    # 缺工具 → False 且不改 profile
    child2 = _FakeChild(names=("ask_peer",))
    assert ensure_tools_visible(child2, COLLAB_TOOL_NAMES) is False
    assert child2.profile["tools"] == ["read_file"]
