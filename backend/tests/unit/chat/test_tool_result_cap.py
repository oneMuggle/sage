"""v7 P0-2：工具结果 cap + spill 持久化单元测试。"""

from __future__ import annotations

import pytest

from backend.chat.tool_result_cap import (
    DEFAULT_TOOL_RESULT_CAP_CHARS,
    SKIP_SPILL_TOOLS,
    cap_tool_result_for_context,
)

pytestmark = pytest.mark.unit


def test_short_content_unchanged():
    content = "short result"
    capped, saved = cap_tool_result_for_context(content, max_chars=1000)
    assert capped == content
    assert saved == 0


def test_long_content_capped():
    content = "x" * 100_000
    capped, saved = cap_tool_result_for_context(content, max_chars=1000)
    assert len(capped) < 1000 + 500  # 留 head+tail+标记余量
    assert saved > 0


def test_cap_preserves_head_and_tail():
    content = "HEAD_MARKER_" + "x" * 50_000 + "_TAIL_MARKER"
    capped, saved = cap_tool_result_for_context(content, max_chars=200)
    assert "HEAD_MARKER" in capped
    assert "TAIL_MARKER" in capped
    assert saved > 0


def test_skip_spill_tool_bypasses_cap():
    content = "x" * 100_000
    # read_spill 在 SKIP_SPILL_TOOLS 中，不应被 cap
    capped, saved = cap_tool_result_for_context(
        content, max_chars=1000, tool_name="read_spill"
    )
    # skip 工具不 cap（直接返回原文）
    assert capped == content
    assert saved == 0


def test_skip_spill_tools_contains_read_spill():
    assert "read_spill" in SKIP_SPILL_TOOLS


def test_default_cap_chars_reasonable():
    assert DEFAULT_TOOL_RESULT_CAP_CHARS >= 10_000
    assert DEFAULT_TOOL_RESULT_CAP_CHARS <= 200_000


def test_env_override_max_chars(monkeypatch):
    monkeypatch.setenv("SAGE_TOOL_RESULT_CAP_CHARS", "500")
    content = "x" * 10_000
    capped, saved = cap_tool_result_for_context(content)
    # env 覆盖后应使用 500 而非默认值
    assert len(capped) < 1000
    assert saved > 0
