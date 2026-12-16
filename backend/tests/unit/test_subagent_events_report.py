"""P2-S：子代理 report 工具汇报投影 + runner report 暴露。

覆盖：
- ``SubagentEventSink``：``report`` 工具 observing → canonical ``task.reported``
  + chat 镜像 phase=report + ``note_report`` 回调（结构化载荷优先取
  arguments，结果文本降级解析；同 tool_call_id 幂等；错误/畸形忽略）；
- ``SubagentRunner``：真实工具注册表含 report 时 profile 白名单补 report
  并追加沟通约定指令；无注册表桩零感知（prompt 逐字不变）。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest

from backend.core.legacy.agent_state import (
    AgentEvent,
    AgentState,
    ToolCallRequest,
    ToolCallResult,
)
from backend.orchestration.subagent_events import PHASE_REPORT, SubagentEventSink
from backend.orchestration.subagent_messaging import REPORT_DIRECTIVE, REPORT_TOOL_NAME

pytestmark = pytest.mark.unit


class _RecordingPublisher:
    def __init__(self) -> None:
        self.events: List[Any] = []

    async def __call__(self, event: Any) -> None:
        self.events.append(event)

    @property
    def types(self) -> List[str]:
        return [e.event_type for e in self.events]


def _make_sink(publisher: Optional[_RecordingPublisher] = None):
    mirror: List[Dict[str, Any]] = []
    reports: List[tuple] = []
    sink = SubagentEventSink(
        run_id="orch-p2s",
        task_id="t1",
        entity_task_id="t1",
        agent_id="researcher",
        goal="调研 X",
        emit_chat=mirror.append,
        publish_event=publisher,
        note_report=lambda report, tool_call_id: reports.append((report, tool_call_id)),
    )
    return sink, mirror, reports


def _acting(tool_id: str, name: str, arguments: Dict[str, Any]) -> AgentEvent:
    return AgentEvent(
        state=AgentState.ACTING,
        iteration=2,
        agent_id="researcher",
        tool_call=ToolCallRequest(id=tool_id, name=name, arguments=arguments),
    )


def _observing(tool_id: str, content: str, is_error: bool = False) -> AgentEvent:
    return AgentEvent(
        state=AgentState.OBSERVING,
        iteration=2,
        agent_id="researcher",
        tool_result=ToolCallResult(
            tool_call_id=tool_id, content=content, is_error=is_error
        ),
    )


# ---------------------------------------------------------------------------
# SubagentEventSink report 投影
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_report_tool_result_publishes_task_reported_and_calls_back():
    publisher = _RecordingPublisher()
    sink, mirror, reports = _make_sink(publisher)
    args = {
        "summary": "已定位根因在解析层",
        "status": "partial",
        "files_changed": ["backend/parser.py"],
        "issues": ["待补回归测试"],
    }

    await sink(_acting("tc-r1", REPORT_TOOL_NAME, args))
    await sink(_observing("tc-r1", json.dumps(args, ensure_ascii=False)))

    reported = [e for e in publisher.events if e.event_type == "task.reported"]
    assert len(reported) == 1
    event = reported[0]
    assert event.entity == {"task_id": "t1", "agent_id": "researcher"}
    assert event.payload["summary"] == "已定位根因在解析层"
    assert event.payload["status"] == "partial"
    assert event.payload["files_changed"] == ["backend/parser.py"]
    assert event.payload["tool_call_id"] == "tc-r1"
    assert len(reports) == 1
    report, tool_call_id = reports[0]
    assert report["summary"] == "已定位根因在解析层"
    assert tool_call_id == "tc-r1"
    # 聊天镜像带 report phase 行内文案
    report_mirror = [m for m in mirror if m.get("phase") == PHASE_REPORT]
    assert len(report_mirror) == 1
    assert "已定位根因在解析层" in report_mirror[0]["live_step"]


@pytest.mark.asyncio()
async def test_report_falls_back_to_result_content_and_dedupes_tool_call():
    publisher = _RecordingPublisher()
    sink, _mirror, reports = _make_sink(publisher)
    payload = json.dumps(
        {"report": {"summary": "结果文本里的汇报", "status": "success"}},
        ensure_ascii=False,
    )

    # ACTING 参数为空（arguments 无 summary）→ 降级从 observing 结果文本解析
    await sink(_acting("tc-r2", REPORT_TOOL_NAME, {}))
    await sink(_observing("tc-r2", payload))
    # 同 tool_call_id 重放 → 幂等（不重复投影）
    await sink(_observing("tc-r2", payload))

    assert [e.event_type for e in publisher.events].count("task.reported") == 1
    assert len(reports) == 1
    assert reports[0][0]["summary"] == "结果文本里的汇报"


@pytest.mark.asyncio()
async def test_report_error_or_malformed_ignored_and_other_tools_unaffected():
    publisher = _RecordingPublisher()
    sink, _mirror, reports = _make_sink(publisher)

    await sink(_acting("tc-e1", REPORT_TOOL_NAME, {"summary": "失败汇报"}))
    await sink(_observing("tc-e1", "boom", is_error=True))
    await sink(_acting("tc-b1", REPORT_TOOL_NAME, {"no_summary": True}))
    await sink(_observing("tc-b1", "不是 JSON"))
    await sink(_acting("tc-ok", "read_file", {"file_path": "/tmp/a"}))
    await sink(_observing("tc-ok", "user 提交了 report 工具"))

    assert "task.reported" not in publisher.types
    assert reports == []


@pytest.mark.asyncio()
async def test_report_without_publisher_still_notifies_parent():
    """合成 run（publish_event=None）仍回调 note_report（聚合/通知可用）。"""
    sink, _mirror, reports = _make_sink(None)
    args = {"summary": "无发布器也汇报"}
    await sink(_acting("tc-n1", REPORT_TOOL_NAME, args))
    await sink(_observing("tc-n1", json.dumps(args)))

    assert len(reports) == 1
    assert reports[0][0]["summary"] == "无发布器也汇报"


@pytest.mark.asyncio()
async def test_report_publish_capped_per_task():
    """L2：与 dispatcher 记账上限同口径 —— 超 MAX_REPORTS_PER_TASK 不再发布。"""
    from backend.orchestration.subagent_messaging import MAX_REPORTS_PER_TASK

    publisher = _RecordingPublisher()
    sink, _mirror, reports = _make_sink(publisher)
    for i in range(MAX_REPORTS_PER_TASK + 2):
        args = {"summary": f"汇报 {i}"}
        await sink(_acting(f"tc-{i}", REPORT_TOOL_NAME, args))
        await sink(_observing(f"tc-{i}", json.dumps(args)))

    assert publisher.types.count("task.reported") == MAX_REPORTS_PER_TASK
    assert len(reports) == MAX_REPORTS_PER_TASK


# ---------------------------------------------------------------------------
# SubagentRunner：report 暴露到 profile 白名单 + 沟通约定指令
# ---------------------------------------------------------------------------


class _Registry:
    def __init__(self, names: List[str]) -> None:
        self._names = set(names)

    def get(self, name: str) -> Any:
        return object() if name in self._names else None


def _make_task(goal: str = "调研 X"):
    from backend.orchestration.models import Task

    return Task(
        task_id="task-t1",
        name="T1",
        description=goal,
        parameters={"goal": goal},
    )


@pytest.mark.asyncio()
async def test_runner_exposes_report_tool_and_appends_directive():
    from backend.orchestration.subagent_runner import SubagentRunner

    captured: Dict[str, Any] = {}

    class _Child:
        def __init__(self, agent_id=None, policy=None):
            self.profile = {"system_prompt": "p", "tools": ["web_search"]}
            self.tool_registry = _Registry(["web_search", REPORT_TOOL_NAME])

        async def run_loop(self, messages, max_iterations=None, llm_config=None):
            captured["profile_tools"] = list(self.profile["tools"])
            captured["user"] = messages[-1]["content"]
            yield AgentEvent(state=AgentState.DONE, content="done")

    with patch(
        "backend.orchestration.subagent_runner.get_enabled_agent",
        return_value={"system_prompt": "p", "tools": ["web_search"]},
    ), patch("backend.orchestration.subagent_runner.SageAgent", _Child):
        runner = SubagentRunner()
        result = await runner(_make_task("调研 X"), "researcher")

    assert result["status"] == "succeeded"
    assert captured["profile_tools"] == ["web_search", REPORT_TOOL_NAME]
    assert captured["user"].startswith("调研 X")
    assert captured["user"].endswith(REPORT_DIRECTIVE)


@pytest.mark.asyncio()
async def test_runner_stub_without_registry_prompt_unchanged():
    from backend.orchestration.subagent_runner import SubagentRunner

    captured: Dict[str, Any] = {}

    class _Stub:
        def __init__(self, agent_id=None, policy=None):
            pass

        async def run_loop(self, messages, max_iterations=None, llm_config=None):
            captured["user"] = messages[-1]["content"]
            yield AgentEvent(state=AgentState.DONE, content="done")

    with patch(
        "backend.orchestration.subagent_runner.get_enabled_agent",
        return_value={"system_prompt": "p", "tools": []},
    ), patch("backend.orchestration.subagent_runner.SageAgent", _Stub):
        runner = SubagentRunner()
        await runner(_make_task("调研 X"), "researcher")

    assert captured["user"] == "调研 X"
    assert REPORT_DIRECTIVE not in captured["user"]
