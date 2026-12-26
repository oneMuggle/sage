"""工具执行分发选择（M1，2026-12-26）。

从 ``backend/core/legacy/agent.py`` 抽出（架构棘轮：agent.py 在 5331 行
基线上，新增逻辑必须落新模块）。决定一个 tool_call 走协程路径还是同步
瞬时直返：

- 任何实现 ``execute_async`` 的工具（agent / dispatch_subagents /
  run_workflow_script / collect_subagents / observe_subagents / 插件）→
  协程对象；
- ``agent`` 无 execute_async（旧测试桩/扩展）→ to_thread 包装；
- ``is_blocking`` → to_thread 包装（保持 ContextVar 可见）；
- ``execute`` 本身是协程函数（report / read_spill）→ 协程对象；
- 其余 → 同步直返；若返回 awaitable（鸭子类型协程）→ 包装为协程，
  绝不把 coroutine 对象当结果透传给模型。

背景（会话 f62999e2 复盘）：此前只有三个白名单名字走协程，``report``
返回 ``<coroutine object ReportTool.execute …>``，``collect_subagents``
恒报"仅支持异步调用（run_loop 内）"。
"""

from __future__ import annotations

import inspect
from typing import Any, Dict, Optional, Tuple

from backend.utils import py_compat

#: 允许注入 ``_tool_call_id`` 的工具名（dispatch 类工具需要它做前端关联/去重）。
_TOOL_CALL_ID_NAMES = ("agent", "dispatch_subagents", "run_workflow_script")

__all__ = ["is_async_executing_tool", "select_tool_execution"]


def is_async_executing_tool(tool: Any) -> bool:
    """工具是否走协程执行（不得进入线程池同步执行通路）。

    用 ``iscoroutinefunction`` 而非 callable 探测 —— MagicMock 等替身对象的
    未声明属性会自动生成 truthy callable 子 mock（legacy 测试 40 例回归的
    根因），真实工具/AsyncMock 的 async 方法才判 True。
    """
    return inspect.iscoroutinefunction(
        getattr(tool, "execute_async", None)
    ) or inspect.iscoroutinefunction(getattr(tool, "execute", None))


def select_tool_execution(
    tool: Any,
    name: str,
    args: Dict[str, Any],
    tool_call_id: Optional[str] = None,
) -> Tuple[Optional[Any], Any, bool]:
    """返回 ``(coro, direct_result, is_direct)``。

    ``is_direct=True`` 时 ``coro`` 为 None，结果即 ``direct_result`` ——
    同步瞬时工具不参与中断竞争，行为与历史一致。
    """
    async_fn = getattr(tool, "execute_async", None)
    if inspect.iscoroutinefunction(async_fn):
        async_kwargs = dict(args)
        if tool_call_id and name in _TOOL_CALL_ID_NAMES:
            async_kwargs["_tool_call_id"] = tool_call_id
        return async_fn(**async_kwargs), None, False
    if name == "agent":
        # 旧式 agent 工具（无 execute_async，测试桩/扩展）回落同步通路。
        # 走 py_compat.to_thread 而非裸 run_in_executor：后者在线程池里
        # 新建空 context，会丢掉 ToolExecutionContext。
        return py_compat.to_thread(tool.execute, **args), None, False
    if getattr(tool, "is_blocking", False):
        # 与 agent 分支同理：保持 current_tool_context() 可见。
        return py_compat.to_thread(tool.execute, **args), None, False
    if inspect.iscoroutinefunction(getattr(tool, "execute", None)):
        return tool.execute(**args), None, False
    result = tool.execute(**args)
    if inspect.isawaitable(result):
        # 鸭子类型协程兜底：绝不把 coroutine 对象当结果透传给模型。
        return result, None, False
    return None, result, True
