"""bash 结构化工具引导单测（会话 0129a189 P1-1）。

对标 hermes `tools/schemas.py::_rewrite_terminal`：仅当 read_file/grep_search
真实可用时，把「别用 shell 读/搜/改文本文件」追加到 bash 描述末尾。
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
        BASH_STRUCTURED_TOOL_GUIDANCE,
        _apply_structured_tool_bash_guidance,
    )

    reg = _StubRegistry(["bash", "read_file", "grep_search", "glob_search"])
    before = reg.get("bash").schema.description
    _apply_structured_tool_bash_guidance(reg)
    after = reg.get("bash").schema.description
    assert after == before + BASH_STRUCTURED_TOOL_GUIDANCE
    assert "不要用本工具读/搜/改文本文件" in after
    assert "read_file" in after
    assert "grep_search" in after


def test_guidance_skipped_when_structured_tools_missing():
    from backend.tools.tool_bundles import _apply_structured_tool_bash_guidance

    reg = _StubRegistry(["bash", "read_file"])  # 缺 grep_search
    before = reg.get("bash").schema.description
    _apply_structured_tool_bash_guidance(reg)
    assert reg.get("bash").schema.description == before


def test_guidance_is_idempotent():
    from backend.tools.tool_bundles import (
        BASH_STRUCTURED_TOOL_GUIDANCE,
        _apply_structured_tool_bash_guidance,
    )

    reg = _StubRegistry(["bash", "read_file", "grep_search"])
    _apply_structured_tool_bash_guidance(reg)
    _apply_structured_tool_bash_guidance(reg)
    desc = reg.get("bash").schema.description
    assert desc.count(BASH_STRUCTURED_TOOL_GUIDANCE.strip()) == 1
