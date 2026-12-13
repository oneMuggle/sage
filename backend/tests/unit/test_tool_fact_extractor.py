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


class TestScoutToolShapes:
    """P2-J: grep_search / glob_search / symbol_search 实际返回形状。"""

    def test_grep_content_matches_parse_file_line_text(self) -> None:
        data = {
            "mode": "content",
            "matches": [
                "C:/repo/a.py:12:def target():",
                "/repo/b.py:3:target()",
                "/repo/c.py:40:value = target",
                "/repo/d.py:99:ignored",
            ],
            "num_matches": 4,
            "root": "/repo",
        }
        facts = extract_facts_from_tool("grep_search", json.dumps(data))

        # 上限 3 条；Windows 盘符冒号不破坏路径/行号切分
        assert len(facts) == 3
        assert facts[0].subject == "C:/repo/a.py:L12"
        assert facts[0].predicate == "grep_match"
        assert "def target()" in facts[0].value
        assert facts[1].subject == "/repo/b.py:L3"

    def test_grep_files_mode_summarizes_paths(self) -> None:
        data = {
            "mode": "files",
            "files": ["/repo/a.py", "/repo/b.py"],
            "num_matches": 2,
            "root": "/repo",
        }
        facts = extract_facts_from_tool("grep_search", json.dumps(data))

        assert len(facts) == 1
        assert facts[0].subject == "/repo"
        assert facts[0].predicate == "grep_files"
        assert "/repo/a.py" in facts[0].value

    def test_glob_summarizes_pattern_and_files(self) -> None:
        data = {
            "pattern": "**/*.py",
            "root": "/repo",
            "files": ["/repo/a.py", "/repo/sub/b.py"],
            "num_files": 2,
            "total_matches": 2,
            "truncated": False,
        }
        facts = extract_facts_from_tool("glob_search", json.dumps(data))

        assert len(facts) == 1
        assert facts[0].subject == "glob:**/*.py"
        assert facts[0].predicate == "glob_files"
        assert "2 个文件" in facts[0].value
        assert "/repo/a.py" in facts[0].value

    def test_symbol_matches_parse_definitions(self) -> None:
        data = {
            "query": "checkpoint",
            "matches": [
                {"name": "save_checkpoint", "kind": "function", "path": "a.py", "line": 10},
                {"name": "Checkpoint", "kind": "class", "path": "b.py", "line": 3},
                {"name": "CHECKPOINT_TTL", "kind": "constant", "path": "c.py", "line": 7},
                {"name": "extra", "kind": "function", "path": "d.py", "line": 1},
            ],
            "total": 4,
        }
        facts = extract_facts_from_tool("symbol_search", json.dumps(data))

        assert len(facts) == 3
        assert facts[0].subject == "a.py:L10"
        assert facts[0].predicate == "symbol_definition"
        assert "save_checkpoint" in facts[0].value
        assert "function" in facts[0].value
        assert facts[1].source == "b.py"

    def test_scout_shapes_fail_open_on_malformed_input(self) -> None:
        assert extract_facts_from_tool("grep_search", "not json") == []
        assert extract_facts_from_tool("glob_search", json.dumps({"pattern": 1})) == []
        assert extract_facts_from_tool("symbol_search", json.dumps({"matches": "x"})) == []
        assert extract_facts_from_tool("grep_search", json.dumps({"mode": "files"})) == []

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
