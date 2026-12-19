"""MCP 外部工具的权限门禁测试（接入 PermissionEnforcer 的 EXECUTE 口径）。"""
from __future__ import annotations

import pytest

from backend.api.permission_routes import RememberScope, _derive_remembered_pattern
from backend.orchestration.subagent_approval import AutoApproveEnforcer
from backend.services import trust_escalation as te
from backend.services.trust_escalation import TrustEscalationEnforcer
from backend.tools.bash_validation import validate_bash
from backend.tools.permissions import (
    PermissionEnforcer,
    PermissionMode,
    ToolCapability,
    classify_tool,
)

MCP_TOOL = "mcp__webdav__webdav_read"


def _enforcer(mode: PermissionMode) -> PermissionEnforcer:
    return PermissionEnforcer(mode=mode, rules=[], bash_validator=validate_bash)


def test_mcp_namespace_is_execute_capability() -> None:
    assert classify_tool(MCP_TOOL) is ToolCapability.EXECUTE
    assert classify_tool("mcp__zotero__search") is ToolCapability.EXECUTE


@pytest.mark.parametrize(
    ("mode", "expect_allowed", "expect_approval"),
    [
        (PermissionMode.READ_ONLY, False, False),
        (PermissionMode.WORKSPACE_WRITE, False, True),
        (PermissionMode.PROMPT, False, True),
        (PermissionMode.FULL_ACCESS, True, False),
    ],
)
def test_mcp_tools_follow_execute_matrix(
    mode: PermissionMode, expect_allowed: bool, expect_approval: bool
) -> None:
    decision = _enforcer(mode).check(MCP_TOOL, {"path": "docs/a.md"})
    assert decision.allowed is expect_allowed
    assert decision.needs_approval is expect_approval
    assert decision.reason


def test_mcp_tool_is_not_auto_trusted(monkeypatch) -> None:
    # 即便入参带 command 字段且已有连续批准记录，也不自动放行
    monkeypatch.setattr(te, "_current_session_id", lambda: "s1")
    monkeypatch.setattr(te, "_consecutive_approvals", lambda _sid, _tool: 99)
    enforcer = TrustEscalationEnforcer(
        _enforcer(PermissionMode.WORKSPACE_WRITE), threshold=1
    )
    for args in ({}, {"command": "ls"}):
        decision = enforcer.check(MCP_TOOL, args)
        assert decision.allowed is False
        assert decision.needs_approval is True


def test_mcp_tool_is_not_auto_approved_by_subagent_wrapper() -> None:
    enforcer = AutoApproveEnforcer(_enforcer(PermissionMode.WORKSPACE_WRITE))
    for args in ({}, {"command": "ls"}):
        decision = enforcer.check(MCP_TOOL, args)
        assert decision.allowed is False
        assert decision.needs_approval is True


@pytest.mark.parametrize("scope", [RememberScope.TOOL, RememberScope.PLUGIN])
def test_mcp_tool_is_never_remembered(scope: RememberScope) -> None:
    assert _derive_remembered_pattern(MCP_TOOL, scope, None) is None


def test_non_mcp_tool_remembering_is_unaffected() -> None:
    assert _derive_remembered_pattern("write_file", RememberScope.TOOL, None) == "write_file"
