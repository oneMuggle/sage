"""工具 schema 预算守卫（P2-H）。

工具 schema 随每个请求固定注入；office_create/office_update 曾占全量工具
schema 的 ~27%。本测试锁定瘦身后的 token 上限，防止结构回涨，同时确认
关键键清单仍对模型可见（office 层 Pydantic 模型 ``extra="forbid"``，
模型必须按名传字段）。
"""

from __future__ import annotations

import json

import pytest

from backend.chat.token_estimator import estimate_tokens
from backend.tools.office_create_tool import OfficeCreateTool
from backend.tools.office_update_tool import OfficeUpdateTool

pytestmark = pytest.mark.unit


def _schema_dict(tool) -> dict:
    return tool.schema.__dict__


def _schema_tokens(tool) -> int:
    return estimate_tokens(json.dumps(_schema_dict(tool), ensure_ascii=False, default=str))


def test_office_create_schema_within_budget():
    """office_create 瘦身后 ≤ 3,800 tokens（原 6,491）。

    含 format_spec 顶层键的结构化声明（防漂移契约测试要求属性集合
    与 WordFormatSpec 模型全等），深层形状在清单式描述里。
    """
    assert _schema_tokens(OfficeCreateTool()) <= 3800


def test_office_update_schema_within_budget():
    """office_update 瘦身后 ≤ 1,200 tokens（原 1,574）。"""
    assert _schema_tokens(OfficeUpdateTool()) <= 1200


def test_office_create_keeps_format_spec_key_inventory():
    """format_spec 折叠为清单式描述，但全部合法键仍须可见。"""
    content = _schema_dict(OfficeCreateTool())["parameters"]["properties"]["content"]
    text = json.dumps(content["properties"]["format_spec"], ensure_ascii=False)
    for key in (
        "page",
        "body",
        "headings",
        "h1",
        "h5",
        "section_breaks",
        "toc",
        "figure_index",
        "table_index",
        "bibliography",
        "first_page_header",
        "even_page_footer",
        "numbering",
        "first_line_indent_chars",
        "page_number_style",
        "tab_right",
        "border_bottom",
    ):
        assert key in text, f"format_spec 缺少键: {key}"


def test_office_create_keeps_content_contract():
    """content 根契约（类型形状/引用占位符/markdown 字符串支持）仍可见。"""
    content = _schema_dict(OfficeCreateTool())["parameters"]["properties"]["content"]
    text = json.dumps(content, ensure_ascii=False)
    for marker in (
        "paragraphs",
        "tables",
        "images",
        "sheets",
        "charts",
        "slides",
        "references",
        "citation_style",
        "format_spec_preset",
        "template_docx_path",
        "{{fig:",
        "{{tbl:",
        "{{fn:",
        "{{en:",
        "markdown",
    ):
        assert marker in text, f"content 契约缺少: {marker}"
