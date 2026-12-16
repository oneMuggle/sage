# ruff: noqa: UP006, UP007, UP035, UP045 — Python 3.8 兼容
"""``report`` 工具 —— 子智能体向父代理提交执行汇报（运行中/完成时）。

报告字段:
- ``summary`` (必填): 一句话摘要（≤200 字）
- ``files_changed`` (可选): 本次修改的文件路径列表
- ``status`` (可选): ``success`` / ``partial`` / ``failed``
- ``issues`` (可选): 遗留问题列表

P2-S（2026-12-16）：编排子代理运行中可多次调用 —— ``SubagentEventSink``
把 observing 结果解析为 canonical ``task.reported`` 事件，dispatcher 记账
进聚合块并经系统通知提示 conductor（子→父运行中双向消息）。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from backend.orchestration.subagent_messaging import REPORT_ITEM_MAX_CHARS
from backend.tools.base import BaseTool, ToolResult, ToolSchema

logger = logging.getLogger(__name__)

_MAX_SUMMARY_LEN = 200
_MAX_FILES = 50
_MAX_ISSUES = 20

_REPORT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {
            "type": "string",
            "maxLength": _MAX_SUMMARY_LEN,
            "description": "一句话摘要（≤200 字），概括本次执行的核心产出",
        },
        "files_changed": {
            "type": "array",
            "items": {"type": "string"},
            "maxItems": _MAX_FILES,
            "description": "本次修改或创建的文件路径列表（相对工作区根）",
        },
        "status": {
            "type": "string",
            "enum": ["success", "partial", "failed"],
            "description": "任务完成状态：success=全部完成, partial=部分完成, failed=失败",
        },
        "issues": {
            "type": "array",
            "items": {"type": "string"},
            "maxItems": _MAX_ISSUES,
            "description": "遗留问题列表（已知但未解决的问题）",
        },
    },
    "required": ["summary"],
}


class ReportTool(BaseTool):
    """子智能体执行报告工具（M4）。"""

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(
            name="report",
            description=(
                "向父代理提交执行汇报。运行中有关键发现/阶段性进展/阻塞时"
                "可多次调用；任务完成时也可提交最终摘要（summary 必填，"
                "一句话，≤200 字），并可列出修改文件与遗留问题。"
            ),
            parameters=_REPORT_SCHEMA,
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        summary = str(kwargs.get("summary", "")).strip()
        if not summary:
            return ToolResult(success=False, error="summary 字段不可为空")
        if len(summary) > _MAX_SUMMARY_LEN:
            summary = summary[:_MAX_SUMMARY_LEN]

        raw_files = kwargs.get("files_changed")
        files_changed: List[str] = []
        if isinstance(raw_files, list):
            for f in raw_files[:_MAX_FILES]:
                if isinstance(f, str) and f.strip():
                    files_changed.append(
                        f.strip()[:REPORT_ITEM_MAX_CHARS]
                    )

        raw_status = kwargs.get("status")
        status: Optional[str] = (
            raw_status if raw_status in ("success", "partial", "failed") else None
        )

        raw_issues = kwargs.get("issues")
        issues: List[str] = []
        if isinstance(raw_issues, list):
            for issue in raw_issues[:_MAX_ISSUES]:
                if isinstance(issue, str) and issue.strip():
                    issues.append(issue.strip()[:REPORT_ITEM_MAX_CHARS])

        report = {
            "summary": summary,
            "files_changed": files_changed,
            "status": status or "success",
            "issues": issues,
        }

        logger.info(
            "report 工具已接收: files=%d issues=%d status=%s",
            len(files_changed),
            len(issues),
            report["status"],
        )

        return ToolResult(
            success=True,
            content={"report": report},
            output=summary,
        )
