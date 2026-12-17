"""双语摘要（prompt / 解析 / 生成）测试。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from backend.research_writing.bilingual_abstract import (
    SYSTEM_BILINGUAL_ABSTRACT,
    build_bilingual_abstract_messages,
    generate_bilingual_abstract,
    parse_bilingual_abstract,
)

pytestmark = pytest.mark.unit


def _payload() -> dict:
    return {
        "zh": {"abstract": "中文摘要正文。", "keywords": ["检索增强", "幻觉检测"]},
        "en": {"abstract": "English abstract text.", "keywords": ["RAG", "hallucination"]},
    }


class _ScriptedLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def chat(self, messages):
        self.calls.append(messages)
        return SimpleNamespace(content=self.responses.pop(0))


def test_build_messages_contains_draft_and_system_rules():
    messages = build_bilingual_abstract_messages("稿件正文 [cite:p1]。")
    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == SYSTEM_BILINGUAL_ABSTRACT
    assert "不要逐字翻译" in messages[0]["content"]
    assert "稿件正文" in messages[1]["content"]


def test_build_messages_rejects_unsupported_pair():
    with pytest.raises(ValueError, match="不支持的 language_pair"):
        build_bilingual_abstract_messages("正文", "fr-en")


def test_parse_valid_json():
    result = parse_bilingual_abstract(json.dumps(_payload(), ensure_ascii=False))
    assert result.language_pair == "zh-en"
    assert result.zh.abstract == "中文摘要正文。"
    assert result.zh.keywords == ("检索增强", "幻觉检测")
    assert result.en.keywords == ("RAG", "hallucination")


def test_parse_fenced_json_and_keyword_cleanup():
    raw = (
        "```json\n"
        + json.dumps(
            {
                "zh": {"abstract": " 中文 ", "keywords": "甲，乙、甲"},
                "en": {"abstract": "en", "keywords": []},
            },
            ensure_ascii=False,
        )
        + "\n```"
    )
    result = parse_bilingual_abstract(raw)
    assert result.zh.abstract == "中文"
    assert result.zh.keywords == ("甲", "乙")
    assert result.en.keywords == ()


def test_parse_rejects_missing_or_empty_sections():
    with pytest.raises(ValueError, match="解析失败"):
        parse_bilingual_abstract("not json")
    with pytest.raises(ValueError, match="en"):
        parse_bilingual_abstract(json.dumps({"zh": {"abstract": "x"}}))
    with pytest.raises(ValueError, match="摘要为空"):
        parse_bilingual_abstract(
            json.dumps({"zh": {"abstract": " "}, "en": {"abstract": "e"}})
        )
    with pytest.raises(ValueError, match="必须是对象"):
        parse_bilingual_abstract(json.dumps(["a"]))


def test_parse_rejects_non_string_abstract():
    with pytest.raises(ValueError, match="必须是字符串"):
        parse_bilingual_abstract(
            json.dumps({"zh": {"abstract": 123}, "en": {"abstract": "e"}})
        )


def test_normalize_bilingual_abstract_accepted_and_rejected():
    from backend.research_writing.bilingual_abstract import (
        normalize_bilingual_abstract,
    )

    valid = normalize_bilingual_abstract(
        {"zh": {"abstract": "x", "keywords": ["a"]}, "en": {"abstract": "e"}}
    )
    assert valid is not None
    assert valid["language_pair"] == "zh-en"
    assert valid["zh"]["keywords"] == ["a"]
    assert normalize_bilingual_abstract({"zh": {}}) is None
    assert normalize_bilingual_abstract(None) is None
    assert (
        normalize_bilingual_abstract(
            {
                "language_pair": "fr-en",
                "zh": {"abstract": "x"},
                "en": {"abstract": "e"},
            }
        )
        is None
    )


@pytest.mark.asyncio()
async def test_generate_calls_llm_and_parses():
    llm = _ScriptedLLM([json.dumps(_payload(), ensure_ascii=False)])
    result = await generate_bilingual_abstract(llm, "稿件正文。")
    assert result.zh.abstract == "中文摘要正文。"
    assert len(llm.calls) == 1
    assert "稿件正文" in llm.calls[0][1]["content"]


@pytest.mark.asyncio()
async def test_generate_wraps_parse_and_llm_failures():
    with pytest.raises(RuntimeError):
        await generate_bilingual_abstract(_ScriptedLLM(["not json"]), "稿件。")
    with pytest.raises(RuntimeError):
        await generate_bilingual_abstract(_ScriptedLLM([""]), "稿件。")

    class _BoomLLM:
        async def chat(self, messages):
            raise ConnectionError("boom")

    with pytest.raises(RuntimeError):
        await generate_bilingual_abstract(_BoomLLM(), "稿件。")
