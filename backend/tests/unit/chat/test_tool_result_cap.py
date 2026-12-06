"""工具结果字符帽 + Spill 持久化单元测试（v7 P0-2 + P0 生产接线）。"""

from __future__ import annotations

import pytest

from backend.chat.spill import SpillStore
from backend.chat.tool_result_cap import (
    DEFAULT_TOOL_RESULT_CAP_CHARS,
    SKIP_SPILL_TOOLS,
    cap_tool_result_for_context,
)

pytestmark = pytest.mark.unit


def test_short_content_unchanged():
    content = "short result"
    capped, consumed = cap_tool_result_for_context(content, max_chars=1000)
    assert capped == content
    assert consumed == len(content)


def test_long_content_capped():
    content = "x" * 100_000
    capped, consumed = cap_tool_result_for_context(content, max_chars=1000)
    assert len(capped) < 1000 + 500  # 留 head+tail+标记余量
    assert consumed == 1000


def test_cap_preserves_head_and_tail():
    content = "HEAD_MARKER_" + "x" * 50_000 + "_TAIL_MARKER"
    capped, consumed = cap_tool_result_for_context(content, max_chars=200)
    assert "HEAD_MARKER" in capped
    assert "TAIL_MARKER" in capped
    assert consumed == 200


def test_skip_spill_tool_bypasses_cap():
    content = "x" * 100_000
    capped, consumed = cap_tool_result_for_context(
        content, max_chars=1000, tool_name="read_spill"
    )
    # skip 工具不 cap（直接返回原文）
    assert capped == content
    assert consumed == len(content)


def test_skip_spill_tools_contains_read_spill():
    assert "read_spill" in SKIP_SPILL_TOOLS


def test_default_cap_chars_is_single_source():
    """P0: cap 默认值是唯一来源（run_loop 的 env 默认也引用它）。"""
    assert DEFAULT_TOOL_RESULT_CAP_CHARS == 102_400
    assert DEFAULT_TOOL_RESULT_CAP_CHARS >= 10_000
    assert DEFAULT_TOOL_RESULT_CAP_CHARS <= 200_000


def test_env_override_max_chars(monkeypatch):
    monkeypatch.setenv("SAGE_TOOL_RESULT_CAP_CHARS", "500")
    content = "x" * 10_000
    capped, consumed = cap_tool_result_for_context(content)
    # env 覆盖后应使用 500 而非默认值
    assert len(capped) < 1000
    assert consumed == 500


# ── P0: Spill 接线（完整原文可回读 + 失败降级） ─────────────────────────────


def _cap(content, tmp_path, remaining=512000, cap=102400):
    store = SpillStore(base_dir=tmp_path)
    return cap_tool_result_for_context(
        content,
        max_chars=cap,
        remaining_budget=remaining,
        session_id="s1",
        tool_name="read_file",
        spill_store=store,
    )


def test_oversized_result_is_spilled_before_truncation(tmp_path):
    content = "HEAD" + "x" * 5000
    text, consumed = _cap(content, tmp_path, cap=1000)
    assert text.startswith("HEAD")
    assert "spill://" in text
    locator = text.split("spill://", 1)[1].split("]")[0]
    page = SpillStore(base_dir=tmp_path).load("spill://" + locator, limit=10000)
    assert page.content == content
    assert consumed == 1000


def test_spill_failure_falls_back_to_plain_truncation(tmp_path, monkeypatch):
    store = SpillStore(base_dir=tmp_path)

    def _boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(store, "save", _boom)
    text, consumed = cap_tool_result_for_context(
        "x" * 5000,
        max_chars=1000,
        remaining_budget=512000,
        session_id="s1",
        spill_store=store,
    )
    assert "工具结果已缩减" in text
    assert "spill://" not in text
    assert consumed == 1000


def test_exhausted_budget_notice_keeps_spill_locator(tmp_path):
    text, consumed = _cap("x" * 5000, tmp_path, remaining=0, cap=1000)
    assert "本次未注入上下文" in text
    assert "spill://" in text
    assert consumed == 0
