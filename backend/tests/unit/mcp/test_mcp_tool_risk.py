"""MCP 工具包装类的风险声明测试（计划 §5.6 前置修复）。"""
from __future__ import annotations

from backend.domain.risk import RiskClass
from backend.mcp.tool import McpPromptTool, McpResourceTool, McpTool


def test_mcp_tool_classes_declare_external_risk() -> None:
    for cls in (McpTool, McpResourceTool, McpPromptTool):
        assert cls.risk is RiskClass.EXTERNAL
