# ruff: noqa: UP006, UP007, UP035, UP045
"""manual_blocks 单元测试：五章草稿结构 / 事实注入 / 块校验。"""
from __future__ import annotations

import pytest

from backend.soft_copyright.manual_blocks import (
    BLOCK_KINDS,
    MAX_BLOCK_CHARS,
    MAX_BLOCKS,
    MAX_TOTAL_CHARS,
    build_draft_blocks,
    normalize_blocks,
)
from backend.soft_copyright.manual_facts import ModuleFact, ProjectFacts

EXPECTED_H1 = ["1、引言", "2、系统概述", "3、系统安装", "4、软件功能", "5、技术支持"]


def _rich_facts() -> ProjectFacts:
    return ProjectFacts(
        software_name="测试系统",
        version="V1.0",
        readme_excerpt="示例说明文本：用于验证 README 摘录注入。",
        entry_points=["main.py", "mycli"],
        dependencies=["requests>=2", "numpy"],
        modules=[
            ModuleFact(rel_path="pkg/core.py", docstring="核心处理逻辑。"),
            ModuleFact(rel_path="pkg/api.py", docstring="对外接口层。"),
        ],
        extensions=["py"],
        file_count=7,
        line_count=123,
    )


def test_build_draft_blocks_five_chapters() -> None:
    blocks = build_draft_blocks(_rich_facts())

    assert [text for kind, text in blocks if kind == "h1"] == EXPECTED_H1
    assert blocks[0] == ("h1", "1、引言")
    for kind, text in blocks:
        assert kind in BLOCK_KINDS
        assert text.strip()
        assert len(text) <= MAX_BLOCK_CHARS


def test_draft_injects_facts() -> None:
    blocks = build_draft_blocks(_rich_facts())
    joined = "\n".join(text for _kind, text in blocks)

    assert "示例说明文本：用于验证 README 摘录注入。" in joined
    assert "测试系统V1.0" in joined
    assert ("h2", "4.1 pkg/core.py") in blocks
    assert ("p", "核心处理逻辑。") in blocks
    assert ("h2", "4.2 pkg/api.py") in blocks
    assert "requests>=2" in joined
    assert "main.py" in joined
    assert "7 个文件" in joined
    assert "123 行" in joined
    assert "Python" in joined


def test_draft_without_facts_uses_generic_wording() -> None:
    facts = ProjectFacts(software_name="最小系统")

    blocks = build_draft_blocks(facts)

    assert [text for kind, text in blocks if kind == "h1"] == EXPECTED_H1
    joined = "\n".join(text for _kind, text in blocks)
    assert "最小系统" in joined
    assert "多种编程语言" in joined
    assert ("h1", "4、软件功能") in blocks
    assert ("p", "本系统包含多个功能模块，各模块的具体功能与实现细节详见源程序文档"
            "及相关技术文档。") in blocks


def test_draft_is_deterministic() -> None:
    assert build_draft_blocks(_rich_facts()) == build_draft_blocks(_rich_facts())


def test_normalize_blocks_accepts_dicts_and_tuples() -> None:
    normalized = normalize_blocks(
        [{"kind": "h1", "text": "标题"}, ("p", "正文内容"), ["b", "加粗行"]]
    )

    assert normalized == [("h1", "标题"), ("p", "正文内容"), ("b", "加粗行")]


def test_normalize_blocks_accepts_draft_output() -> None:
    draft = build_draft_blocks(_rich_facts())
    assert normalize_blocks(draft) == draft


def test_normalize_blocks_rejects_unknown_kind() -> None:
    with pytest.raises(ValueError, match="kind"):
        normalize_blocks([{"kind": "h3", "text": "标题"}])


def test_normalize_blocks_rejects_blank_text() -> None:
    with pytest.raises(ValueError, match="text"):
        normalize_blocks([("p", "   ")])
    with pytest.raises(ValueError, match="text"):
        normalize_blocks([{"kind": "p"}])
    with pytest.raises(ValueError, match="text"):
        normalize_blocks([{"kind": "p", "text": 123}])


def test_normalize_blocks_rejects_oversize_text() -> None:
    with pytest.raises(ValueError, match=str(MAX_BLOCK_CHARS)):
        normalize_blocks([("p", "x" * (MAX_BLOCK_CHARS + 1))])


def test_normalize_blocks_rejects_too_many_blocks() -> None:
    with pytest.raises(ValueError, match="上限"):
        normalize_blocks([("p", "x")] * (MAX_BLOCKS + 1))


def test_normalize_blocks_rejects_bad_shape() -> None:
    with pytest.raises(ValueError, match="格式"):
        normalize_blocks(["h1"])
    with pytest.raises(ValueError, match="格式"):
        normalize_blocks([("p",)])
    with pytest.raises(ValueError, match="格式"):
        normalize_blocks([("p", "a", "b")])


def test_normalize_blocks_rejects_total_chars_over_cap() -> None:
    per_block = MAX_BLOCK_CHARS
    blocks = [("p", "x" * per_block)] * (MAX_TOTAL_CHARS // per_block + 1)
    with pytest.raises(ValueError, match="总字符数"):
        normalize_blocks(blocks)


def test_normalize_blocks_strips_xml_illegal_chars() -> None:
    assert normalize_blocks([("p", "a\x00b\x07c")]) == [("p", "abc")]


def test_normalize_blocks_rejects_text_with_only_control_chars() -> None:
    with pytest.raises(ValueError, match="text"):
        normalize_blocks([("p", "\x00\x07")])
