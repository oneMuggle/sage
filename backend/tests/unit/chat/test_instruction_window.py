"""项目指令冻结窗口 + 偏差公告（P2-D）单元测试。

覆盖：
- ``instructions_from_cascade`` 对级联路径 / fallback 路径的条目提取；
- 窗口冻结语义（窗口内逐字节稳定、作用域切换重冻、无会话键不缓存、
  超长键不缓存、LRU 有界、end/peek）；
- 偏差计算（changed / added / removed）；
- 公告渲染（标签结构、内容截断、条目上限、硬上限降级、标签字面量中性化）。
"""

from __future__ import annotations

import pytest

from backend.chat.instruction_window import (
    MAX_DEVIATION_ENTRIES,
    NOTICE_MAX_CHARS,
    NOTICE_TAG,
    InstructionDeviation,
    InstructionEntry,
    InstructionWindows,
    compute_instruction_deviation,
    instruction_windows,
    instructions_from_cascade,
    render_instruction_notice,
    reset_instruction_windows,
)
from backend.chat.project_context import ContextEntry, ProjectContext
from backend.chat.project_context_cascade import CascadeLayer, ProjectContextCascade

CLOSE_TAG = "</" + NOTICE_TAG[1:]


def _ctx_entry(path: str, content: str, source: str = "sage_md") -> ContextEntry:
    return ContextEntry(path=path, source=source, content=content)


def _entry(path: str, content: str, source: str = "sage_md") -> InstructionEntry:
    return InstructionEntry(path=path, source=source, content=content)


# ==================== instructions_from_cascade ====================


def test_instructions_from_cascade_collects_global_then_layers():
    cascade = ProjectContextCascade(
        workspace_root="/ws",
        layers=[
            CascadeLayer(
                project_id="p1",
                project_name="P1",
                path="/ws",
                entries=[_ctx_entry("/ws/SAGE.md", "项目规则")],
            ),
            CascadeLayer(
                project_id="p2",
                project_name="P2",
                path="/ws/sub",
                entries=[
                    _ctx_entry("/ws/sub/CLAUDE.md", "子项目规则", source="claude_md")
                ],
            ),
        ],
        global_entries=[
            _ctx_entry("/home/u/.sage/SAGE.md", "全局规则", source="user_sage_md")
        ],
    )

    entries = instructions_from_cascade(cascade)

    assert [e.path for e in entries] == [
        "/home/u/.sage/SAGE.md",
        "/ws/SAGE.md",
        "/ws/sub/CLAUDE.md",
    ]
    assert entries[2].source == "claude_md"
    assert entries[1].content == "项目规则"


def test_instructions_from_cascade_uses_fallback_entries():
    cascade = ProjectContextCascade(
        workspace_root="/ws",
        fallback=ProjectContext(
            workspace_root="/ws",
            entries=[_ctx_entry("/ws/CLAUDE.md", "向上发现规则", source="claude_md")],
        ),
    )

    entries = instructions_from_cascade(cascade)

    assert len(entries) == 1
    assert entries[0].path == "/ws/CLAUDE.md"
    assert entries[0].source == "claude_md"


# ==================== 窗口冻结语义 ====================


def test_freeze_returns_stable_block_within_window():
    windows = InstructionWindows()
    first = windows.freeze(
        "s1", [_entry("/ws/SAGE.md", "旧规则")], "BLOCK-OLD", scope_key="/ws"
    )
    assert first.block == "BLOCK-OLD"

    # 文件已在磁盘上变化（live 与 block 都变了），但窗口内必须返回冻结快照
    second = windows.freeze(
        "s1", [_entry("/ws/SAGE.md", "新规则")], "BLOCK-NEW", scope_key="/ws"
    )

    assert second.block == "BLOCK-OLD"
    assert second.entries == first.entries
    assert second.entries[0].content == "旧规则"


def test_scope_change_refreezes_with_live():
    windows = InstructionWindows()
    windows.freeze("s1", [_entry("/a/SAGE.md", "A")], "BLOCK-A", scope_key="/a")

    switched = windows.freeze(
        "s1", [_entry("/b/SAGE.md", "B")], "BLOCK-B", scope_key="/b"
    )

    assert switched.block == "BLOCK-B"
    assert switched.entries[0].path == "/b/SAGE.md"


def test_no_session_id_passthrough_not_cached():
    windows = InstructionWindows()
    live = [_entry("/ws/SAGE.md", "规则")]

    result = windows.freeze(None, live, "LIVE", scope_key="/ws")
    assert result.block == "LIVE"
    assert result.entries == tuple(live)
    assert windows.peek(None, scope_key="/ws") is None


def test_overlong_session_key_not_cached():
    windows = InstructionWindows()
    key = "x" * 200

    result = windows.freeze(key, [_entry("/ws/SAGE.md", "规则")], "LIVE")

    assert result.block == "LIVE"
    assert windows.peek(key) is None


def test_lru_is_bounded():
    windows = InstructionWindows(max_sessions=2)
    windows.freeze("s1", [_entry("/1.md", "1")], "B1")
    windows.freeze("s2", [_entry("/2.md", "2")], "B2")
    windows.freeze("s3", [_entry("/3.md", "3")], "B3")

    assert windows.peek("s1") is None  # 最早的被淘汰
    assert windows.peek("s2").block == "B2"
    assert windows.peek("s3").block == "B3"


def test_peek_scope_mismatch_returns_none():
    windows = InstructionWindows()
    windows.freeze("s1", [_entry("/a/SAGE.md", "A")], "B", scope_key="/a")

    assert windows.peek("s1", scope_key="/b") is None
    assert windows.peek("s1", scope_key="/a").block == "B"


def test_end_clears_window():
    windows = InstructionWindows()
    windows.freeze("s1", [_entry("/ws/SAGE.md", "规则")], "B")

    windows.end("s1")

    assert windows.peek("s1") is None


# ==================== 偏差计算 ====================


def test_compute_deviation_changed_added_removed():
    frozen = [
        _entry("/ws/SAGE.md", "旧规则"),
        _entry("/ws/CLAUDE.md", "保留", source="claude_md"),
    ]
    live = [
        _entry("/ws/SAGE.md", "新规则"),
        _entry("/ws/AGENTS.md", "新增规则", source="agents_md"),
    ]

    deviation = compute_instruction_deviation(frozen, live)
    by_path = {d.path: d for d in deviation}

    assert by_path["/ws/SAGE.md"].status == "changed"
    assert by_path["/ws/SAGE.md"].content == "新规则"
    assert by_path["/ws/AGENTS.md"].status == "added"
    assert by_path["/ws/CLAUDE.md"].status == "removed"
    assert by_path["/ws/CLAUDE.md"].content == ""


def test_compute_deviation_source_change_counts_as_changed():
    frozen = [_entry("/ws/X.md", "同内容", source="sage_md")]
    live = [_entry("/ws/X.md", "同内容", source="claude_md")]

    deviation = compute_instruction_deviation(frozen, live)

    assert len(deviation) == 1
    assert deviation[0].status == "changed"


def test_compute_deviation_empty_when_identical():
    entries = [_entry("/ws/SAGE.md", "规则")]
    assert compute_instruction_deviation(entries, list(entries)) == []


# ==================== 公告渲染 ====================


def test_render_notice_empty_when_no_deviation():
    assert render_instruction_notice([]) == ""


def test_render_notice_contains_tag_and_new_content():
    deviation = [
        InstructionDeviation(
            status="changed",
            path="/ws/SAGE.md",
            source="sage_md",
            content="新规则：使用 ruff",
        )
    ]

    text = render_instruction_notice(deviation)

    assert text.startswith(NOTICE_TAG)
    assert text.endswith(CLOSE_TAG)
    assert "<system-reminder>" in text
    assert "已更新" in text
    assert "/ws/SAGE.md" in text
    assert "新规则：使用 ruff" in text


def test_render_notice_covers_added_and_removed_sections():
    deviation = [
        InstructionDeviation(status="added", path="/ws/AGENTS.md", content="新增"),
        InstructionDeviation(status="removed", path="/ws/OLD.md"),
    ]

    text = render_instruction_notice(deviation)

    assert "新增" in text
    assert "/ws/AGENTS.md" in text
    assert "已移除" in text
    assert "/ws/OLD.md" in text


def test_render_notice_clips_long_content():
    text = render_instruction_notice(
        [InstructionDeviation(status="changed", path="/ws/SAGE.md", content="长" * 5000)]
    )

    assert len(text) <= NOTICE_MAX_CHARS
    assert "…" in text


def test_render_notice_hard_cap_with_many_long_entries():
    deviation = [
        InstructionDeviation(
            status="changed", path=f"/ws/f{i}.md", content="长" * 5000
        )
        for i in range(20)
    ]

    text = render_instruction_notice(deviation)

    assert 0 < len(text) <= NOTICE_MAX_CHARS
    assert text.startswith(NOTICE_TAG)
    assert text.endswith(CLOSE_TAG)


def test_render_notice_caps_entry_count_with_omission_note():
    deviation = [
        InstructionDeviation(status="added", path=f"/ws/f{i}.md", content="内容")
        for i in range(MAX_DEVIATION_ENTRIES + 3)
    ]

    text = render_instruction_notice(deviation)

    assert text.count("- ") == MAX_DEVIATION_ENTRIES
    assert "另有 3 个文件变化未列出" in text


def test_render_notice_neutralizes_close_tag_literal_in_content():
    text = render_instruction_notice(
        [
            InstructionDeviation(
                status="changed",
                path="/ws/SAGE.md",
                content=f"前文 {CLOSE_TAG} 后文",
            )
        ]
    )

    # 内容里的闭合标签字面量被中性化：只剩公告自身的唯一闭合标签
    assert text.count(CLOSE_TAG) == 1
    assert "＜" in text


# ==================== 单例 ====================


def test_singleton_and_reset():
    reset_instruction_windows()
    instruction_windows().freeze("s1", [_entry("/ws/SAGE.md", "规则")], "B")
    assert instruction_windows().peek("s1").block == "B"

    reset_instruction_windows()
    assert instruction_windows().peek("s1") is None


@pytest.mark.parametrize("status", ["changed", "added", "removed"])
def test_deviation_status_values_are_stable(status):
    """状态字符串是模块契约（渲染与调用方共用），钉住取值。"""
    deviation = InstructionDeviation(status=status, path="/ws/X.md")
    assert deviation.status == status
