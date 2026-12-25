"""``load_tool_group`` 元工具（2026-12-25 M10）。

模型显式加载默认延迟的重型工具组（见 ``backend/tools/tool_groups.py``）：
调用后组内工具注册进当前注册表，从下一步迭代起出现在可用工具列表。
会话级持久化（``sessions.metadata.tool_groups``）使后续回合自动重放。
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from backend.domain.risk import RiskClass
from backend.domain.tool_policy import ToolPolicy

from .base import BaseTool, ToolResult, ToolSchema
from .tool_groups import (
    TOOL_GROUPS,
    get_deferred_group_manager,
    record_session_group,
)

logger = logging.getLogger(__name__)


class LoadToolGroupTool(BaseTool):
    """按需加载默认延迟的重型工具组。"""

    risk = RiskClass.READ

    def __init__(self, registry: Any, policy: Optional[ToolPolicy] = None) -> None:
        super().__init__(policy=policy)
        self._registry = registry

    def _build_schema(self) -> ToolSchema:
        mgr = get_deferred_group_manager(self._registry)
        groups = list(mgr.available_groups()) if mgr is not None else []
        descs = "；".join(
            f"{g}：{TOOL_GROUPS[g].description}" for g in groups if g in TOOL_GROUPS
        )
        params = {
            "type": "object",
            "properties": {
                "group": {
                    "type": "string",
                    "enum": groups,
                    "description": "要加载的工具组名",
                },
            },
            "required": ["group"],
        }
        return ToolSchema(
            name="load_tool_group",
            description=(
                "按需加载默认未加载的重型工具组（延迟加载以节省上下文）。"
                "当用户任务需要以下工具时，先调用本工具加载；"
                f"成功后的工具从下一步起可用：{descs}。"
                "已加载的组重复调用返回 already_loaded。"
            ),
            parameters=params,
        )

    def execute(self, group: str = "", **kwargs: Any) -> ToolResult:
        mgr = get_deferred_group_manager(self._registry)
        if mgr is None:
            return ToolResult(
                success=False,
                error="deferred_groups_unavailable: 当前注册表未启用延迟工具组",
            )
        name = str(group or "").strip().lower()
        available = mgr.available_groups()
        if not name:
            return ToolResult(
                success=False,
                error=f"group 必填；可选：{', '.join(available)}",
            )
        installed, status = mgr.load(name)
        if status == "unknown":
            return ToolResult(
                success=False,
                error=f"unknown_tool_group: {group!r}；可选：{', '.join(available)}",
            )
        if status == "failed":
            return ToolResult(
                success=False,
                error=f"tool_group_load_failed: 工具组 {name} 安装失败",
            )
        if status == "already_loaded":
            return ToolResult(
                success=True,
                content={
                    "group": name,
                    "status": "already_loaded",
                    "loaded": [],
                    "message": f"工具组 {name} 已加载，无需重复调用。",
                },
            )
        # 会话级持久化：后续回合自动重放（新对话实例也保留工具面）。
        try:
            from backend.tools.context import current_tool_context

            ctx = current_tool_context()
            session_id = getattr(ctx, "session_id", None) if ctx is not None else None
            if session_id:
                record_session_group(session_id, name)
        except Exception:  # noqa: BLE001 — 持久化失败不影响本次加载
            logger.debug("load_tool_group: 会话持久化失败", exc_info=True)
        return ToolResult(
            success=True,
            content={
                "group": name,
                "status": "loaded",
                "loaded": installed,
                "count": len(installed),
                "message": (
                    f"已加载工具组 {name}（{len(installed)} 个工具："
                    f"{', '.join(installed[:12])}{'…' if len(installed) > 12 else ''}）。"
                    "这些工具从下一次调用起可用。"
                ),
            },
        )


__all__ = ["LoadToolGroupTool"]
