# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容，保留 typing 注解
"""子代理只读注册表的扩展工具（P5）。

``build_readonly_tool_registry`` 在核心只读工具（文件/检索/浏览器/记忆）
之后调用 :func:`register_subagent_read_extras` 注册本模块的扩展：

- ``lsp`` —— 语言服务器只读语义导航（READ；workspace 边界同 symbol_search）。

P5-T2 追加会话历史工具（session_search + 子代理预算版 session_read）。
惰性 import 工具模块：agent_tool → subagent_extras → tools 为单向边，无循环。
"""

from __future__ import annotations

from typing import Any

__all__ = ["register_subagent_read_extras"]


def register_subagent_read_extras(registry: Any, policy: Any) -> None:
    """把扩展只读工具（lsp / 会话历史）注册进子代理注册表。"""
    from .lsp_tool import LspTool

    registry.register(LspTool(policy=policy))
