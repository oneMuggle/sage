# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容
"""M1 回归：async 工具在 run_loop 工具执行通路里必须被 await。

复现的线上故障（会话 f62999e2，2026-12-26）：``_await_tool_execution_inner``
只对 ``agent / dispatch_subagents / run_workflow_script`` 三个白名单名字走
协程路径，其余工具一律同步 ``tool.execute(**args)``。于是：

- ``report``（``ReportTool.execute`` 是 ``async def``）把未 await 的
  ``<coroutine object ReportTool.execute …>`` 字符串当工具结果塞回模型；
- ``collect_subagents``（只实现了 ``execute_async``）永远返回
  "仅支持异步调用（run_loop 内）"，conductor 收不到后台子代理聚合结果。

修复后 ``_await_tool_execution_inner`` 按能力探测（execute_async / 协程
execute / 返回 awaitable）统一走协程路径，且 async 工具不进入并行池。
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from backend.core.legacy.agent import SageAgent
from backend.tools.base import ToolResult
from backend.tools.report_tool import ReportTool
from backend.tools.subagent_tool import CollectSubagentsTool

pytestmark = pytest.mark.unit


def _agent_with_tool(tool: Any) -> SageAgent:
    agent = SageAgent()
    registry = MagicMock()
    registry.get = lambda name: tool if name == getattr(tool, "name", None) else None
    agent.tool_registry = registry
    return agent


@pytest.mark.asyncio()
async def test_report_tool_async_execute_is_awaited():
    """report 的 async execute 必须被 await，结果信封不是 coroutine 字符串。"""
    tool = ReportTool()
    agent = _agent_with_tool(tool)

    cancelled, result = await agent._await_tool_execution_inner(
        tool=tool,
        name="report",
        args={
            "summary": "关键发现：仓库可读",
            "status": "partial",
            "issues": ["scout 事实需更正"],
        },
        tool_call_id="tc-report-1",
    )

    assert cancelled is False
    assert isinstance(result, ToolResult)
    assert result.success is True
    report = result.content["report"]
    assert report["summary"] == "关键发现：仓库可读"
    assert report["status"] == "partial"
    assert report["issues"] == ["scout 事实需更正"]


@pytest.mark.asyncio()
async def test_collect_subagents_execute_async_reachable():
    """collect_subagents 必须能经 run_loop 通路收取后台聚合结果。"""

    class _FakeDispatcher:
        async def wait_background(self, timeout: Any) -> str:
            self.timeout = timeout
            return "聚合结果：8/8 子任务完成"

    dispatcher = _FakeDispatcher()
    tool = CollectSubagentsTool(dispatcher)
    agent = _agent_with_tool(tool)

    cancelled, result = await agent._await_tool_execution_inner(
        tool=tool,
        name="collect_subagents",
        args={"timeout_secs": 5},
        tool_call_id="tc-collect-1",
    )

    assert cancelled is False
    assert isinstance(result, ToolResult)
    assert result.success is True
    assert result.content == "聚合结果：8/8 子任务完成"
    assert dispatcher.timeout == 5.0


@pytest.mark.asyncio()
async def test_collect_subagents_snapshot_mode_reachable():
    """collect_subagents(wait=False) 快照形态同样走 execute_async。"""

    class _FakeDispatcher:
        async def wait_background(self, timeout: Any) -> str:  # pragma: no cover
            raise AssertionError("wait=False 不应进入等待分支")

        def background_snapshot(self) -> dict:
            return {"done": 2, "total": 8}

    tool = CollectSubagentsTool(_FakeDispatcher())
    agent = _agent_with_tool(tool)

    cancelled, result = await agent._await_tool_execution_inner(
        tool=tool,
        name="collect_subagents",
        args={"wait": False},
    )

    assert cancelled is False
    assert result.success is True
    assert result.content == {"done": 2, "total": 8}


@pytest.mark.asyncio()
async def test_execute_async_only_tool_probed_generically():
    """任何实现 execute_async 的第三方/插件工具都被统一探测（不再靠名字白名单）。"""

    class _AsyncOnlyTool:
        name = "custom_async_tool"

        def __init__(self) -> None:
            self.called = False

        async def execute_async(self, **kwargs: Any) -> ToolResult:
            self.called = True
            return ToolResult(success=True, content={"echo": kwargs["value"]})

    tool = _AsyncOnlyTool()
    agent = _agent_with_tool(tool)

    cancelled, result = await agent._await_tool_execution_inner(
        tool=tool,
        name=tool.name,
        args={"value": 42},
    )

    assert cancelled is False
    assert tool.called is True
    assert result.content == {"echo": 42}


@pytest.mark.asyncio()
async def test_sync_execute_returning_awaitable_is_awaited():
    """同步 execute 返回 awaitable 的鸭子类型工具也不能把 coroutine 漏给模型。"""

    async def _coro() -> ToolResult:
        return ToolResult(success=True, content="awaited-ok")

    class _DuckTool:
        name = "duck_async_tool"

        def execute(self, **kwargs: Any) -> Any:
            return _coro()

    tool = _DuckTool()
    agent = _agent_with_tool(tool)

    cancelled, result = await agent._await_tool_execution_inner(
        tool=tool,
        name=tool.name,
        args={},
    )

    assert cancelled is False
    assert isinstance(result, ToolResult)
    assert result.content == "awaited-ok"


def test_async_tool_excluded_from_parallel_pool():
    """异步执行工具不进并行池（池内是线程同步 execute）。"""

    class _AsyncOnlyTool:
        name = "custom_async_tool"
        risk = "read"
        concurrency_safe = True
        is_blocking = False

        async def execute_async(self, **kwargs: Any) -> ToolResult:  # pragma: no cover
            return ToolResult(success=True)

    class _ReportLikeTool:
        name = "report_like"
        risk = "read"
        concurrency_safe = True
        is_blocking = False

        async def execute(self, **kwargs: Any) -> ToolResult:  # pragma: no cover
            return ToolResult(success=True)

    class _FakeTc:
        def __init__(self, name: str) -> None:
            self.name = name
            self.arguments = "{}"

    for tool in (_AsyncOnlyTool(), _ReportLikeTool()):
        agent = _agent_with_tool(tool)
        # 池资格判定在权限检查前就应拒绝 —— enforcer 传 None 证明没走到预检。
        assert agent._is_pool_eligible_call(_FakeTc(tool.name), None) is False
