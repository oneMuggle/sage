"""EnqueueOffPeakTool 单测（TEC v2 G3）。

覆盖：
- 成功入队：service.create_task 被正确调用，返回 task_id + status
- 参数校验：空 title / 空 prompt / 过长 title / 过长 prompt / 无效 idle_level
- 会话绑定：无上下文报错 / 跨会话拒绝
- 队列满：5 个 QUEUED 任务时拒绝新入队
- 服务不可用：service_getter 返回 None 时报错
- 工具注册：通过 bundle 正确注册到 registry
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from unittest.mock import MagicMock

import pytest

from backend.domain.execution_conditions import IdleLevel
from backend.domain.off_peak import (
    MAX_QUEUED_PER_SESSION,
    OffPeakQueueFullError,
    OffPeakStatus,
)
from backend.tools.context import (
    ToolExecutionContext,
    reset_tool_context,
    set_tool_context,
)
from backend.tools.off_peak import (
    EnqueueOffPeakTool,
    _resolve_session_id,
)

pytestmark = pytest.mark.unit

SESSION_A = "sess-alpha"
SESSION_B = "sess-beta"


@dataclass
class FakeOffPeakTask:
    task_id: str
    session_id: str
    title: str
    status: OffPeakStatus
    created_at: datetime
    result_session_id: Optional[str] = None
    next_retry_at: Optional[datetime] = None


def _make_task(task_id: str = "offp_test1", title: str = "测试任务") -> FakeOffPeakTask:
    return FakeOffPeakTask(
        task_id=task_id,
        session_id=SESSION_A,
        title=title,
        status=OffPeakStatus.QUEUED,
        created_at=datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc),  # noqa: UP017 — datetime.UTC 是 Py 3.11+, win7 跑 3.8
    )


def _bind_session(session_id: str = SESSION_A):
    """Set tool context; returns reset token."""
    return set_tool_context(
        ToolExecutionContext(
            session_id=session_id,
            stream_id="stream-1",
            binding_generation=0,
            office_doc_scope=frozenset(),
        )
    )


def _make_service(queued_count: int = 0) -> MagicMock:
    service = MagicMock()
    service.create_task.return_value = _make_task()
    if queued_count >= MAX_QUEUED_PER_SESSION:
        service.create_task.side_effect = OffPeakQueueFullError("queue full")
    service.list_tasks.return_value = [
        _make_task(f"offp_existing_{i}") for i in range(queued_count)
    ]
    return service


class TestResolveSessionId:
    """会话解析逻辑。"""

    def test_uses_context_session_when_no_explicit(self):
        token = _bind_session(SESSION_A)
        try:
            session, error = _resolve_session_id(None)
            assert session == SESSION_A
            assert error is None
        finally:
            reset_tool_context(token)

    def test_accepts_matching_explicit_session(self):
        token = _bind_session(SESSION_A)
        try:
            session, error = _resolve_session_id(SESSION_A)
            assert session == SESSION_A
            assert error is None
        finally:
            reset_tool_context(token)

    def test_rejects_cross_session(self):
        token = _bind_session(SESSION_A)
        try:
            session, error = _resolve_session_id(SESSION_B)
            assert session is None
            assert error is not None
            assert "跨会话" in error
        finally:
            reset_tool_context(token)

    def test_no_context_returns_error(self):
        # 不设置上下文，直接调用
        session, error = _resolve_session_id(None)
        assert session is None
        assert error is not None
        assert "工具执行上下文" in error or "session_id" in error


class TestEnqueueOffPeakToolExecution:
    """工具执行逻辑。"""

    def test_successful_enqueue(self):
        token = _bind_session()
        try:
            service = _make_service()
            tool = EnqueueOffPeakTool(service_getter=lambda: service)

            result = tool.execute(title="整理笔记", prompt="把所有待整理笔记汇总")

            assert result.success is True
            assert result.content["task_id"] == "offp_test1"
            assert result.content["status"] == "queued"
            service.create_task.assert_called_once()
            call_kwargs = service.create_task.call_args
            assert call_kwargs.kwargs["session_id"] == SESSION_A
            assert call_kwargs.kwargs["title"] == "整理笔记"
            assert call_kwargs.kwargs["idle_level_required"] == IdleLevel.DEEP
        finally:
            reset_tool_context(token)

    def test_empty_title_rejected(self):
        token = _bind_session()
        try:
            tool = EnqueueOffPeakTool(service_getter=lambda: _make_service())
            result = tool.execute(title="", prompt="做点什么")
            assert result.success is False
            assert "非空" in result.error
        finally:
            reset_tool_context(token)

    def test_empty_prompt_rejected(self):
        token = _bind_session()
        try:
            tool = EnqueueOffPeakTool(service_getter=lambda: _make_service())
            result = tool.execute(title="任务", prompt="")
            assert result.success is False
            assert "非空" in result.error
        finally:
            reset_tool_context(token)

    def test_title_too_long(self):
        token = _bind_session()
        try:
            tool = EnqueueOffPeakTool(service_getter=lambda: _make_service())
            result = tool.execute(title="x" * 81, prompt="做点什么")
            assert result.success is False
            assert "过长" in result.error
        finally:
            reset_tool_context(token)

    def test_prompt_too_long(self):
        token = _bind_session()
        try:
            tool = EnqueueOffPeakTool(service_getter=lambda: _make_service())
            result = tool.execute(title="任务", prompt="x" * 4001)
            assert result.success is False
            assert "过长" in result.error
        finally:
            reset_tool_context(token)

    def test_invalid_idle_level(self):
        token = _bind_session()
        try:
            tool = EnqueueOffPeakTool(service_getter=lambda: _make_service())
            result = tool.execute(title="任务", prompt="做点什么", idle_level="medium")
            assert result.success is False
            assert "idle_level" in result.error
        finally:
            reset_tool_context(token)

    def test_no_context_error(self):
        # 不设置上下文
        tool = EnqueueOffPeakTool(service_getter=lambda: _make_service())
        result = tool.execute(title="任务", prompt="做点什么")
        assert result.success is False
        assert "上下文" in result.error or "session_id" in result.error

    def test_service_unavailable(self):
        token = _bind_session()
        try:
            tool = EnqueueOffPeakTool(service_getter=lambda: None)
            result = tool.execute(title="任务", prompt="做点什么")
            assert result.success is False
            assert "未初始化" in result.error
        finally:
            reset_tool_context(token)

    def test_queue_full_rejected(self):
        token = _bind_session()
        try:
            service = _make_service(queued_count=MAX_QUEUED_PER_SESSION)
            tool = EnqueueOffPeakTool(service_getter=lambda: service)

            result = tool.execute(title="任务", prompt="做点什么")

            assert result.success is False
            assert "队列已满" in result.error
            # 上限检查与创建在 service/repository 同一事务内完成。
            service.create_task.assert_called_once()
        finally:
            reset_tool_context(token)

    def test_short_idle_level_accepted(self):
        token = _bind_session()
        try:
            service = _make_service()
            tool = EnqueueOffPeakTool(service_getter=lambda: service)

            result = tool.execute(title="任务", prompt="做点什么", idle_level="short")

            assert result.success is True
            call_kwargs = service.create_task.call_args
            assert call_kwargs.kwargs["idle_level_required"] == IdleLevel.SHORT
        finally:
            reset_tool_context(token)

    def test_priority_forwarded(self):
        token = _bind_session()
        try:
            service = _make_service()
            tool = EnqueueOffPeakTool(service_getter=lambda: service)

            result = tool.execute(title="任务", prompt="p", priority=4)

            assert result.success is True
            assert service.create_task.call_args.kwargs["priority"] == 4
            assert result.content["priority"] == 4
        finally:
            reset_tool_context(token)

    def test_priority_out_of_range_rejected(self):
        token = _bind_session()
        try:
            service = _make_service()
            tool = EnqueueOffPeakTool(service_getter=lambda: service)

            result = tool.execute(title="任务", prompt="p", priority=11)

            assert result.success is False
            assert "priority" in (result.error or "")
        finally:
            reset_tool_context(token)


class TestEnqueueOffPeakToolRegistration:
    """工具注册。"""

    def test_tool_registered_via_bundle(self):
        from backend.tools import ToolRegistry
        from backend.tools.tool_bundles import _install_off_peak

        registry = ToolRegistry()
        ctx = MagicMock()
        ctx.registry = registry
        ctx.policy = MagicMock()

        _install_off_peak(ctx)

        tool = registry.get("enqueue_off_peak")
        assert tool is not None
        assert isinstance(tool, EnqueueOffPeakTool)
