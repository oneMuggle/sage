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


def test_read_byte_truncated_hints_paging():
    # 字节截断且已到截断后的最后一行 → 提示用 offset/limit 分页
    next_offset, hint = read_page_hints(0, 10, 10, True, 5 * 1024 * 1024)
    assert next_offset is None
    assert "分页" in hint
    assert str(5 * 1024 * 1024) in hint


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
