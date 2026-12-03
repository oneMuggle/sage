"""TEC M3 工具策略收窄测试 —— toolDenylist + background deny。

覆盖：
- ToolRegistry.apply_denylist 摘除已注册工具
- build_child_tool_policy 在 policy_root 缺失但有收紧策略时仍返回 ToolPolicy
- SubagentRunner.__init__ 透传 denied_tools / background_mode
- AgentTool.execute_async 在 background_mode="deny" 时拒绝后台派发
- DispatchSubagentsTool.execute_async 在 deny_background=True 时拒绝后台派发
"""

from __future__ import annotations

import asyncio
from typing import Any

from backend.domain.tool_names import CONTINUATION_DENIED_TOOLS
from backend.domain.tool_policy import BACKGROUND_ALLOW, BACKGROUND_DENY, ToolPolicy
from backend.orchestration.subagent_runner import (
    SubagentRunner,
    build_child_tool_policy,
)
from backend.tools.base import BaseTool, ToolResult, ToolSchema
from backend.tools.registry import ToolRegistry


def _run(coro: Any) -> Any:
    """在独立事件循环里跑协程（避免依赖 pytest-asyncio 插件）。"""
    return asyncio.new_event_loop().run_until_complete(coro)


# ── apply_denylist ──────────────────────────────────────────────


class _DummyTool(BaseTool):
    def __init__(self, name: str) -> None:
        self._name = name
        super().__init__()

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(name=self._name, description="dummy", parameters={})

    def execute(self, **kwargs: Any) -> ToolResult:
        return ToolResult(success=True, data="ok")

    async def execute_async(self, **kwargs: Any) -> ToolResult:
        return ToolResult(success=True, data="ok")


class TestApplyDenylist:
    def test_removes_registered_tools(self) -> None:
        registry = ToolRegistry()
        registry.register(_DummyTool("agent"))
        registry.register(_DummyTool("read_file"))
        registry.register(_DummyTool("dispatch_subagents"))

        removed = registry.apply_denylist(["agent", "dispatch_subagents"])

        assert sorted(removed) == ["agent", "dispatch_subagents"]
        assert registry.exists("agent") is False
        assert registry.exists("dispatch_subagents") is False
        assert registry.exists("read_file") is True

    def test_ignores_unregistered_names(self) -> None:
        registry = ToolRegistry()
        registry.register(_DummyTool("read_file"))

        removed = registry.apply_denylist(["nonexistent", "read_file"])

        assert removed == ["read_file"]
        assert registry.exists("read_file") is False

    def test_empty_denylist_is_noop(self) -> None:
        registry = ToolRegistry()
        registry.register(_DummyTool("agent"))

        removed = registry.apply_denylist([])

        assert removed == []
        assert registry.exists("agent") is True

    def test_deduplicates_names(self) -> None:
        registry = ToolRegistry()
        registry.register(_DummyTool("agent"))

        removed = registry.apply_denylist(["agent", "agent", "agent"])

        assert removed == ["agent"]


# ── build_child_tool_policy ─────────────────────────────────────


class TestBuildChildToolPolicy:
    def test_no_root_no_restriction_returns_none(self) -> None:
        assert build_child_tool_policy(None, None) is None

    def test_no_root_with_denied_tools_returns_policy(self) -> None:
        policy = build_child_tool_policy(
            None, None, denied_tools=frozenset({"agent"})
        )
        assert policy is not None
        assert policy.denied_tools == frozenset({"agent"})
        assert policy.workspace_root is None

    def test_no_root_with_background_deny_returns_policy(self) -> None:
        policy = build_child_tool_policy(
            None, None, background_mode=BACKGROUND_DENY
        )
        assert policy is not None
        assert policy.background_mode == BACKGROUND_DENY

    def test_with_root_returns_policy(self) -> None:
        policy = build_child_tool_policy("/tmp/workspace", None)
        assert policy is not None
        assert policy.workspace_root == "/tmp/workspace"
        assert policy.denied_tools == frozenset()
        assert policy.background_mode == BACKGROUND_ALLOW

    def test_continuation_denylist_propagated(self) -> None:
        policy = build_child_tool_policy(
            "/tmp/ws",
            None,
            denied_tools=CONTINUATION_DENIED_TOOLS,
            background_mode=BACKGROUND_DENY,
        )
        assert policy is not None
        assert "agent" in policy.denied_tools
        assert "dispatch_subagents" in policy.denied_tools
        assert policy.background_mode == BACKGROUND_DENY


# ── SubagentRunner init passthrough ─────────────────────────────


class TestSubagentRunnerInit:
    def test_default_denied_tools_empty(self) -> None:
        runner = SubagentRunner()
        assert runner._denied_tools == frozenset()
        assert runner._background_mode == BACKGROUND_ALLOW

    def test_denied_tools_stored_as_frozenset(self) -> None:
        runner = SubagentRunner(denied_tools=["agent", "dispatch_subagents"])
        assert runner._denied_tools == frozenset({"agent", "dispatch_subagents"})

    def test_background_mode_stored(self) -> None:
        runner = SubagentRunner(background_mode=BACKGROUND_DENY)
        assert runner._background_mode == BACKGROUND_DENY


# ── AgentTool background deny ───────────────────────────────────


class TestAgentToolBackgroundDeny:
    def test_background_denied_when_policy_says_deny(self) -> None:
        from backend.tools.agent_tool import AgentTool

        policy = ToolPolicy(background_mode=BACKGROUND_DENY)
        tool = AgentTool(policy=policy)

        result = _run(
            tool.execute_async(background=True, prompt="test", description="test")
        )
        assert result.success is False
        assert "background_dispatch_denied" in (result.error or "")

    def test_background_allowed_when_policy_default(self) -> None:
        from backend.tools.agent_tool import AgentTool

        tool = AgentTool()
        result = _run(
            tool.execute_async(background=True, prompt="test", description="test")
        )
        # 后续步骤可能因缺少 LLM 配置等失败，但不应是 background_dispatch_denied
        if not result.success:
            assert "background_dispatch_denied" not in (result.error or "")


# ── DispatchSubagentsTool background deny ───────────────────────


class _FakeDispatcher:
    """最小 dispatcher 桩 —— 记录后台派发调用。"""

    def __init__(self, bg_result: Any = None) -> None:
        self.bg_result = bg_result
        self.bg_calls: list = []

    def start_background_dispatch(self, tasks: Any) -> Any:
        self.bg_calls.append(tasks)
        return self.bg_result


class TestDispatchSubagentsToolBackgroundDeny:
    def test_background_denied_when_flag_set(self) -> None:
        from backend.tools.subagent_tool import DispatchSubagentsTool

        dispatcher = _FakeDispatcher()
        tool = DispatchSubagentsTool(dispatcher, deny_background=True)

        result = _run(
            tool.execute_async(
                background=True, tasks=[{"task_id": "t1", "goal": "test"}]
            )
        )
        assert result.success is False
        assert "background_dispatch_denied" in (result.error or "")
        assert dispatcher.bg_calls == []

    def test_background_allowed_when_flag_not_set(self) -> None:
        from backend.tools.subagent_tool import DispatchSubagentsTool

        dispatcher = _FakeDispatcher(bg_result=None)  # 模拟限额满
        tool = DispatchSubagentsTool(dispatcher, deny_background=False)

        result = _run(
            tool.execute_async(
                background=True, tasks=[{"task_id": "t1", "goal": "test"}]
            )
        )
        # 不报 background_dispatch_denied（可能报限额，但不是 deny 策略）
        if not result.success:
            assert "background_dispatch_denied" not in (result.error or "")
        assert len(dispatcher.bg_calls) == 1


# ── CONTINUATION_DENIED_TOOLS 内容验证 ──────────────────────────

class TestContinuationDeniedTools:
    def test_contains_agent_tools(self) -> None:
        assert "agent" in CONTINUATION_DENIED_TOOLS
        assert "dispatch_subagents" in CONTINUATION_DENIED_TOOLS
        assert "collect_subagents" in CONTINUATION_DENIED_TOOLS
        assert "observe_subagents" in CONTINUATION_DENIED_TOOLS

    def test_contains_persistence_tools(self) -> None:
        assert "update_sage_config" in CONTINUATION_DENIED_TOOLS
        assert "schedule_task" in CONTINUATION_DENIED_TOOLS
        assert "cancel_scheduled_task" in CONTINUATION_DENIED_TOOLS
        assert "wake_session_at" in CONTINUATION_DENIED_TOOLS
        assert "wake_on_background" in CONTINUATION_DENIED_TOOLS
        assert "wait_background" in CONTINUATION_DENIED_TOOLS

    def test_is_frozenset(self) -> None:
        assert isinstance(CONTINUATION_DENIED_TOOLS, frozenset)


# ── SageAgent 侧 denylist 生效 ──────────────────────────────────


class TestSageAgentDenylistEnforcement:
    """SageAgent 构造时按 policy.denied_tools 从注册表摘除工具。"""

    def test_denied_tool_absent_from_registry(self) -> None:
        from backend.core.legacy.agent import SageAgent

        policy = ToolPolicy(denied_tools=frozenset({"agent"}))
        agent = SageAgent(policy=policy)

        assert agent.tool_registry.exists("agent") is False
        # 未被禁的工具仍在
        assert agent.tool_registry.exists("read_file") is True

    def test_no_denylist_keeps_agent_tool(self) -> None:
        from backend.core.legacy.agent import SageAgent

        agent = SageAgent()
        assert agent.tool_registry.exists("agent") is True
