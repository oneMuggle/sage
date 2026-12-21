# backend/tests/unit/test_literature_perspective.py
# ruff: noqa: UP006, UP007, UP035, UP045
"""STORM 视角提问（perspective）+ deep_research 可选接线测试。"""
from __future__ import annotations

import asyncio
import json

from backend.literature.perspective import (
    build_persona_queries,
    compress_dialogue_history,
    count_words,
    parse_personas,
    parse_query_list,
    unused_evidence_questions,
)
from backend.wiki.deep_research import generate_search_queries


def test_parse_personas_json_fenced_and_dict() -> None:
    raw = '```json\n["方法学者", "产业应用者", "方法学者", "伦理学者"]\n```'
    assert parse_personas(raw) == ("方法学者", "产业应用者", "伦理学者")
    assert parse_personas('{"personas": ["A", "B"]}') == ("A", "B")
    lines = "1. 方法学者\n- 产业应用者\n\n"
    assert parse_personas(lines) == ("方法学者", "产业应用者")


def test_compress_dialogue_history_keeps_recent_and_drops_old_answers() -> None:
    turns = [
        {"user": "q0", "agent": "a0"},
        {"user": "q1", "agent": "a1"},
        {"user": "q2", "agent": "a2 [1][2]"},
        {"user": "q3", "agent": "a3"},
    ]
    text = compress_dialogue_history(turns, recent=2)
    assert "q0" in text
    assert "a0" not in text
    assert "q1" in text
    assert "a1" not in text
    assert "Omit the answer here due to space limit." in text
    assert "a2" in text
    assert "[1][2]" not in text
    assert "q3" in text
    assert "a3" in text
    assert compress_dialogue_history([]) == "N/A"


def test_compress_dialogue_history_limits_words_preserving_newlines() -> None:
    turns = [(f"q{i}", f"a{i} " + "word " * 50) for i in range(4)]
    text = compress_dialogue_history(turns, recent=4, max_words=30)
    assert count_words(text) <= 30
    assert "\n" in text


def test_unused_evidence_questions_filters_used_and_scores_focus() -> None:
    results = [
        {"url": "u1", "title": "used", "snippet": "graph"},
        {"url": "u2", "title": "graph memory retrieval", "snippet": "graph memory"},
        {"url": "u3", "title": "unrelated", "snippet": "cooking"},
        {"url": "u4", "title": "graph graph", "snippet": "graph only"},
    ]
    out = unused_evidence_questions(
        ["u1"], results, focus="graph memory", limit=2
    )
    urls = [row["url"] for row in out]
    assert "u1" not in urls
    assert urls[0] == "u2"
    assert len(out) == 2
    assert "graph memory" in out[0]["question"]
    assert out[0]["title"] == "graph memory retrieval"


def test_parse_query_list_falls_back() -> None:
    assert parse_query_list('["q1", "q2"]') == ("q1", "q2")
    assert parse_query_list("not json", fallback=["fb"]) == ("fb",)
    assert parse_query_list("not json") == ()


def test_build_persona_queries_with_fake_llm_and_fallback() -> None:
    async def good(messages, temperature=0.7):
        return json.dumps(["方法学者 query1", "方法学者 query2"], ensure_ascii=False)

    got = asyncio.run(build_persona_queries("主题", ["方法学者"], good))
    assert got == ("方法学者 query1", "方法学者 query2")

    async def broken(messages, temperature=0.7):
        raise RuntimeError("boom")

    fb = asyncio.run(build_persona_queries("主题", ["方法学者"], broken))
    assert fb == ("方法学者 主题",)


def test_generate_search_queries_default_path_uses_one_call() -> None:
    calls = []

    async def llm(messages, temperature=0.7):
        calls.append(messages)
        return '["base 1", "base 2"]'

    got = asyncio.run(generate_search_queries("主题", llm))
    assert got == ["base 1", "base 2"]
    assert len(calls) == 1


def test_generate_search_queries_with_perspectives_merges() -> None:
    replies = iter(
        [
            '["base 1"]',
            '["方法学者", "应用者"]',
            '["persona query 1", "persona query 2"]',
        ]
    )

    async def llm(messages, temperature=0.7):
        return next(replies)

    got = asyncio.run(generate_search_queries("主题", llm, perspectives=True))
    assert got[0] == "base 1"
    assert "persona query 1" in got
    assert len(got) <= 8
