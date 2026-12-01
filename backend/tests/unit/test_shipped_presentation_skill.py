"""shipped 技能 presentation-from-document（Layer B 文档转 PPT 规程）。

只覆盖 SKILL.md 层（纯 markdown，无 Python 代码路径）：

1. shipped 目录扫描能发现该技能，frontmatter 解析干净；
2. 正文写清与 ppt-making / design-deck 的分工边界与关键目录约定；
3. 自动激活：文档转 PPT 类消息命中本技能，天气类消息不命中。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.skills.skill_md.auto_activation import auto_activate
from backend.skills.skill_md.frontmatter import parse as parse_frontmatter
from backend.skills.skill_md.loader import _discover_shipped_dir
from backend.skills.skill_md.skill import SkillMdDocument

pytestmark = pytest.mark.unit

_SHIPPED = _discover_shipped_dir()
_SKILL_NAME = "presentation-from-document"


def _load_doc(skill_dir: Path) -> SkillMdDocument:
    """解析单个 shipped SKILL.md；allowed-tools 是空格分隔字符串。"""
    front, body = parse_frontmatter((skill_dir / "SKILL.md").read_text(encoding="utf-8"))
    return SkillMdDocument(
        name=str(front.get("name") or skill_dir.name),
        description=str(front.get("description") or ""),
        when_to_use=str(front.get("when_to_use") or ""),
        allowed_tools=tuple(str(front.get("allowed-tools") or "").split()),
        body=body,
        base_dir=skill_dir,
    )


def _shipped_docs() -> dict:
    assert _SHIPPED is not None, "shipped 目录应存在"
    docs = {}
    for skill_dir in sorted(_SHIPPED.iterdir()):
        if (skill_dir / "SKILL.md").is_file():
            doc = _load_doc(skill_dir)
            docs[doc.name] = doc
    return docs


def _auto_activation_names(message: str) -> set:
    assert _SHIPPED is not None
    result = auto_activate(message, list(_shipped_docs().values()))
    return set(result.names)


def test_skill_discovered() -> None:
    assert _SKILL_NAME in _shipped_docs()


def test_frontmatter_fields_valid() -> None:
    front = _shipped_docs()[_SKILL_NAME]
    assert front.name == _SKILL_NAME
    assert front.description
    assert front.when_to_use
    assert front.allowed_tools
    assert "read_file" in front.allowed_tools
    assert "write_file" in front.allowed_tools


def test_body_declares_gates_paths_and_boundaries() -> None:
    body = _shipped_docs()[_SKILL_NAME].body
    # 硬门禁与关键目录约定
    assert "文字保真" in body
    assert "_source_md" in body
    assert "_slides" in body
    # 与既有技能的分工边界
    assert "ppt-making" in body
    assert "design-deck" in body


@pytest.mark.parametrize(
    "message",
    [
        "把这篇文档做成幻灯片",
        "根据文档生成 PPT",
        "把这份 PDF 做成 PPT",
        "文档转 PPT",
    ],
)
def test_auto_activation_hits_skill(message: str) -> None:
    assert _SKILL_NAME in _auto_activation_names(message)


def test_unrelated_message_does_not_hit_skill() -> None:
    assert _SKILL_NAME not in _auto_activation_names("今天天气怎么样")
