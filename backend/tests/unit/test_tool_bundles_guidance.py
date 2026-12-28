"""bash 结构化工具引导单测（会话 0129a189 P1-1）。

对标 hermes `tools/schemas.py::_rewrite_terminal`：仅当 read_file/grep_search
真实可用时，把「别用 shell 读/搜/改文本文件」追加到 bash 描述末尾；文案按
实际可用结构化工具动态生成（review M3）。
"""

from __future__ import annotations

from backend.tools.base import BaseTool, ToolResult, ToolSchema


class _StubTool(BaseTool):
    def __init__(self, name: str, description: str = "desc") -> None:
        super().__init__()
        self._stub_name = name
        self._stub_desc = description

    def _build_schema(self) -> ToolSchema:
        return ToolSchema(name=self._stub_name, description=self._stub_desc)

    def execute(self, **kwargs):
        return ToolResult(success=True)


class _StubRegistry:
    def __init__(self, names):
        self._tools = {n: _StubTool(n) for n in names}

    def list_names(self):
        return list(self._tools.keys())

    def get(self, name):
        return self._tools.get(name)


def test_guidance_appended_when_structured_tools_available():
    from backend.tools.tool_bundles import (
        BASH_STRUCTURED_TOOL_GUIDANCE_MARKER,
        _apply_structured_tool_bash_guidance,
        _build_bash_guidance,
    )

    reg = _StubRegistry(["bash", "read_file", "grep_search", "glob_search"])
    before = reg.get("bash").schema.description
    _apply_structured_tool_bash_guidance(reg)
    after = reg.get("bash").schema.description
    # 文案按实际可用工具动态生成：有 glob_search / 无 edit_file
    assert after == before + _build_bash_guidance(
        {"bash", "read_file", "grep_search", "glob_search"}
    )
    assert BASH_STRUCTURED_TOOL_GUIDANCE_MARKER in after
    assert "read_file" in after
    assert "grep_search" in after
    assert "glob_search" in after
    assert "edit_file" not in after
    assert "write_file" not in after


def test_guidance_skipped_when_structured_tools_missing():
    from backend.tools.tool_bundles import _apply_structured_tool_bash_guidance

    reg = _StubRegistry(["bash", "read_file"])  # 缺 grep_search
    before = reg.get("bash").schema.description
    _apply_structured_tool_bash_guidance(reg)
    assert reg.get("bash").schema.description == before


def test_guidance_is_idempotent():
    from backend.tools.tool_bundles import (
        BASH_STRUCTURED_TOOL_GUIDANCE_MARKER,
        _apply_structured_tool_bash_guidance,
    )

    reg = _StubRegistry(["bash", "read_file", "grep_search"])
    _apply_structured_tool_bash_guidance(reg)
    _apply_structured_tool_bash_guidance(reg)
    desc = reg.get("bash").schema.description
    assert desc.count(BASH_STRUCTURED_TOOL_GUIDANCE_MARKER) == 1


def test_guidance_wired_in_real_registration():
    """review M3：真实 register_all_tools 链路（含 get_schemas_for_llm 出口）。"""
    from backend.domain.network_policy import NetworkPolicy
    from backend.domain.tool_policy import ToolPolicy
    from backend.tools import ToolRegistry, register_all_tools
    from backend.tools.tool_bundles import BASH_STRUCTURED_TOOL_GUIDANCE_MARKER

    registry = ToolRegistry()
    register_all_tools(registry, policy=ToolPolicy(), network_policy=NetworkPolicy())

    desc = registry.get("bash").schema.description
    assert BASH_STRUCTURED_TOOL_GUIDANCE_MARKER in desc
    assert "read_file" in desc
    assert "grep_search" in desc
    schemas = {s["name"]: s for s in registry.get_schemas_for_llm()}
    assert BASH_STRUCTURED_TOOL_GUIDANCE_MARKER in schemas["bash"]["description"]


def test_guidance_wired_in_agent_full_registry(tmp_path):
    """P2-T3（§257 review M3 遗留）：general-purpose 子代理 registry 也带 bash 引导。"""
    from backend.domain.tool_policy import ToolPolicy
    from backend.tools.agent_tool import AgentTool
    from backend.tools.subagent_roles import BUILTIN_ROLES
    from backend.tools.tool_bundles import BASH_STRUCTURED_TOOL_GUIDANCE_MARKER

    tool = AgentTool(
        policy=ToolPolicy(workspace_root=str(tmp_path)), llm_client=object()
    )
    registry = tool._build_role_registry(BUILTIN_ROLES["general-purpose"])

    desc = registry.get("bash").schema.description
    assert BASH_STRUCTURED_TOOL_GUIDANCE_MARKER in desc
    assert "read_file" in desc
    assert "grep_search" in desc


def test_guidance_reflects_filtered_profile_registry(tmp_path):
    """review M4：profile 过滤后的 registry 引导只宣传实际可用的结构化工具。"""
    from backend.domain.tool_policy import ToolPolicy
    from backend.tools.agent_tool import AgentTool
    from backend.tools.subagent_roles import SubagentRole
    from backend.tools.tool_bundles import BASH_STRUCTURED_TOOL_GUIDANCE_MARKER

    role = SubagentRole(
        role_id="reader-writer",
        label="Reader",
        description="",
        kind="profile",
        profile={"id": "reader-writer", "tools": ["bash", "read_file", "grep_search"]},
    )
    tool = AgentTool(
        policy=ToolPolicy(workspace_root=str(tmp_path)), llm_client=object()
    )
    registry = tool._build_role_registry(role)

    desc = registry.get("bash").schema.description
    assert BASH_STRUCTURED_TOOL_GUIDANCE_MARKER in desc
    assert "read_file" in desc
    assert "grep_search" in desc
    # 过滤后不在注册表内的工具不得被宣传
    assert "write_file" not in desc
    assert "edit_file" not in desc
    assert "glob_search" not in desc
