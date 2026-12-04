"""tool_fact_extractor 单元测试 —— 已知工具前缀的结构化结果提取。"""
from __future__ import annotations

import json

from backend.orchestration.tool_fact_extractor import extract_facts_from_tool


class TestExtractFactsFromTool:
    def test_search_result_extracts_url_and_title(self) -> None:
        data = {"url": "https://example.com", "title": "Example", "snippet": "A snippet"}
        facts = extract_facts_from_tool("web_search_google", json.dumps(data))

        assert len(facts) == 1
        assert facts[0].subject == "https://example.com"
        assert facts[0].predicate == "search_result"
        assert "Example" in facts[0].value
        assert "A snippet" in facts[0].value

    def test_search_result_with_link_key(self) -> None:
        data = {"link": "https://example.org", "title": "Org Page"}
        facts = extract_facts_from_tool("search_bing", json.dumps(data))

        assert len(facts) == 1
        assert facts[0].subject == "https://example.org"

    def test_read_file_extracts_path_and_range(self) -> None:
        data = {"path": "/code/main.py", "content": "def hello(): pass", "line_range": [1, 5]}
        facts = extract_facts_from_tool("read_file", json.dumps(data))

        assert len(facts) == 1
        assert facts[0].subject == "/code/main.py:L1-L5"
        assert facts[0].predicate == "file_content"
        assert facts[0].source == "/code/main.py"

    def test_read_file_without_line_range(self) -> None:
        data = {"path": "/code/util.py", "content": "import os"}
        facts = extract_facts_from_tool("read_file", json.dumps(data))

        assert len(facts) == 1
        assert facts[0].subject == "/code/util.py"

    def test_listing_extracts_entries(self) -> None:
        data = {"path": "/src", "entries": ["a.py", "b.py", "c.py"]}
        facts = extract_facts_from_tool("list_dir", json.dumps(data))

        assert len(facts) == 1
        assert facts[0].subject == "/src"
        assert facts[0].predicate == "directory_listing"
        assert "a.py" in facts[0].value

    def test_find_tool_uses_listing_extractor(self) -> None:
        data = {"path": "/tests", "files": ["test_a.py", "test_b.py"]}
        facts = extract_facts_from_tool("find_files", json.dumps(data))

        assert len(facts) == 1
        assert facts[0].predicate == "directory_listing"

    def test_unknown_tool_returns_empty(self) -> None:
        facts = extract_facts_from_tool("custom_tool", '{"key": "value"}')
        assert facts == []

    def test_non_json_returns_empty(self) -> None:
        facts = extract_facts_from_tool("web_search", "plain text not json")
        assert facts == []

    def test_non_dict_json_returns_empty(self) -> None:
        facts = extract_facts_from_tool("web_search", json.dumps([1, 2, 3]))
        assert facts == []

    def test_empty_tool_name_returns_empty(self) -> None:
        facts = extract_facts_from_tool("", '{"url": "x"}')
        assert facts == []

    def test_empty_content_returns_empty(self) -> None:
        facts = extract_facts_from_tool("web_search", "")
        assert facts == []

    def test_value_truncated_at_limit(self) -> None:
        long_content = "x" * 1000
        data = {"path": "/big.py", "content": long_content}
        facts = extract_facts_from_tool("read_file", json.dumps(data))

        assert len(facts) == 1
        assert len(facts[0].value) <= 501

    def test_search_missing_url_returns_empty(self) -> None:
        data = {"title": "No URL Here"}
        facts = extract_facts_from_tool("web_search", json.dumps(data))
        assert facts == []

    def test_listing_empty_entries_returns_empty(self) -> None:
        data = {"path": "/empty", "entries": []}
        facts = extract_facts_from_tool("list_dir", json.dumps(data))
        assert facts == []

    def test_grep_tool_recognized(self) -> None:
        data = {"path": "/src", "items": ["match1.py", "match2.py"]}
        facts = extract_facts_from_tool("grep_code", json.dumps(data))

        assert len(facts) == 1
        assert facts[0].predicate == "directory_listing"
