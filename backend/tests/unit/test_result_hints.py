"""result_hints 纯函数单测（会话 0129a189 P1-1：续读/截断 hint）。

对标 opencode `read.ts` / pi：截断不是死胡同——把「下一步该怎么读」直接写进结果。
"""

from __future__ import annotations

from backend.tools.result_hints import (
    glob_truncated_hint,
    grep_truncated_hint,
    read_page_hints,
)


def test_read_middle_page_gives_next_offset_and_hint():
    # 3 行中显示第 1-2 行 → 还有 1 行
    next_offset, hint = read_page_hints(0, 2, 3, False, 1024 * 1024)
    assert next_offset == 3
    assert "offset=3" in hint
    assert "1-2" in hint
    assert "共 3 行" in hint


def test_read_last_page_no_hint():
    next_offset, hint = read_page_hints(0, 3, 3, False, 1024 * 1024)
    assert next_offset is None
    assert hint == ""


def test_read_byte_truncated_last_prefix_line_hints_grep():
    # review H1：字节截断且已是前缀最后一行 → 不得引导 offset/limit 越过截断边界
    next_offset, hint = read_page_hints(0, 10, 10, True, 5 * 1024 * 1024)
    assert next_offset is None
    assert str(5 * 1024 * 1024) in hint
    assert "grep_search" in hint
    assert "分页读取剩余内容" not in hint


def test_read_byte_truncated_middle_prefix_line_notes_prefix_limit():
    # 前缀内仍可翻页，但必须注明截断边界（不能把前缀行数冒充全文件）
    next_offset, hint = read_page_hints(0, 5, 10, True, 5 * 1024 * 1024)
    assert next_offset == 6
    assert "offset=6" in hint
    assert "仅前 10 行" in hint
    assert "grep_search" in hint


def test_grep_and_glob_hints_mention_limits():
    from backend.tools.search_tools import (
        GLOB_MAX_RESULTS,
        GREP_CONTENT_MAX_MATCHES,
        GREP_FILES_MAX_MATCHES,
    )

    grep_hint = grep_truncated_hint()
    assert "截断" in grep_hint
    assert str(GREP_CONTENT_MAX_MATCHES) in grep_hint
    assert str(GREP_FILES_MAX_MATCHES) in grep_hint
    assert "output_mode=files" in grep_hint

    glob_hint = glob_truncated_hint()
    assert "截断" in glob_hint
    assert str(GLOB_MAX_RESULTS) in glob_hint


def test_read_changed_note_merged_with_paging():
    from backend.tools.result_hints import CHANGED_READ_HINT

    next_offset, hint = read_page_hints(0, 2, 3, False, 1024, changed=True)
    assert next_offset == 3
    assert "offset=3" in hint
    assert CHANGED_READ_HINT in hint
    assert "已修改" in hint


def test_read_changed_note_alone_on_last_page():
    next_offset, hint = read_page_hints(0, 3, 3, False, 1024, changed=True)
    assert next_offset is None
    assert "已修改" in hint


def test_read_changed_false_keeps_legacy_output():
    assert read_page_hints(0, 3, 3, False, 1024, changed=False) == (None, "")


def test_read_changed_with_truncated_combo():
    """review L1：truncated + changed 组合——截断提示与变更提示以换行分隔并存。"""
    from backend.tools.result_hints import CHANGED_READ_HINT

    next_offset, hint = read_page_hints(0, 10, 10, True, 51200, changed=True)
    assert next_offset is None
    assert "grep_search" in hint
    assert CHANGED_READ_HINT in hint
    assert "\n" in hint
