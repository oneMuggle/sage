"""行级 Markdown 渲染器测试。"""
from __future__ import annotations

from backend.cli.console_markdown import MarkdownRenderer


def _render(text: str, *, color: bool = False) -> str:
    renderer = MarkdownRenderer(color=color)
    return renderer.feed(text) + renderer.flush()


def test_heading_list_quote_and_hr_without_color():
    text = "# 标题\n- 项目 A\n> 引用\n---\n"
    assert _render(text) == "标题\n• 项目 A\n│ 引用\n" + "─" * 24 + "\n"


def test_inline_styles_without_color():
    text = "这是 **粗体**、`代码`、*斜体* 和 [链接](https://example.com)\n"
    assert _render(text) == "这是 粗体、代码、斜体 和 链接 (https://example.com)\n"


def test_inline_styles_with_color_include_ansi():
    text = "**粗体** `代码` *斜体*\n"
    rendered = _render(text, color=True)
    assert "\x1b[1m粗体\x1b[0m" in rendered
    assert "\x1b[36m代码\x1b[0m" in rendered
    assert "\x1b[3m斜体\x1b[0m" in rendered


def test_code_fence_suppresses_inline_processing():
    text = "```python\nprint('**not bold**')\n```\n"
    rendered = _render(text)
    assert "**not bold**" in rendered


def test_cross_chunk_line_buffering():
    renderer = MarkdownRenderer()
    assert renderer.feed("你") == ""
    assert renderer.feed("好") == ""
    assert renderer.feed("\n下一行") == "你好\n"
    assert renderer.flush() == "下一行\n"


def test_flush_empty_when_no_pending():
    renderer = MarkdownRenderer()
    assert renderer.feed("完整行\n") == "完整行\n"
    assert renderer.flush() == ""


def test_snake_case_is_not_italic():
    assert _render("变量 snake_case_name 保持不变\n") == "变量 snake_case_name 保持不变\n"


def test_ordered_list_passes_through():
    assert _render("1. 第一项\n2. 第二项\n") == "1. 第一项\n2. 第二项\n"


def test_horizontal_rule_variants():
    assert _render("* * *\n") == "─" * 24 + "\n"


def test_heading_levels_strip_hashes_without_color():
    assert _render("### 三级标题\n") == "三级标题\n"


def test_links_with_color_expand_url_dimmed():
    rendered = _render("[文档](https://example.com)\n", color=True)
    assert "文档" in rendered
    assert "https://example.com" in rendered
