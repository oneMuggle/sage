# ruff: noqa: UP006, UP007, UP035, UP045
"""LLM 步骤的提示词模板（供 prepare 写入 provenance/<stage>/prompt.md）。"""
from __future__ import annotations

PROMPTS = {
    "search.md": (
        "# 检索计划\n\n"
        "你正在为以下主题做文献检索：\n\n"
        "**{topic}**\n\n"
        "用户确认范围（scope.json）：\n\n{scope}\n\n"
        "---\n\n"
        "请生成检索查询并写入 `provenance/{stage}/result.json`，格式：\n\n"
        "```json\n"
        '{{"request_id": "<from request.json>", '
        '"artifacts": {{"query_log.jsonl": [{{"query": "...", "site_id": "...", '
        '"result_count": N}}], "papers.jsonl": [{{"paper_key": "...", '
        '"title": "...", "authors": ["..."], "year": "...", "venue": "...", '
        '"doi": "...", "url": "..."}}]}}}}\n'
        "```\n"
    ),
    "evidence.md": (
        "# 证据抽取\n\n"
        "阅读 `papers.jsonl` 与检索结果，抽取 ≥3 条证据（每条关联一个 paper_key）。\n\n"
        "写入 `provenance/{stage}/result.json`，格式：\n\n"
        "```json\n"
        '{{"request_id": "...", "artifacts": {{"evidence.jsonl": '
        '[{{"evidence_id": "ev-1", "paper_key": "...", '
        '"kind": "finding|quote|data", "text": "..."}}]}}}}\n'
        "```\n"
    ),
    "outline.md": (
        "# 生成大纲\n\n"
        "根据 `scope.json`、`papers.jsonl`、`evidence.jsonl` 生成论文大纲。\n\n"
        "写入 `provenance/{stage}/result.json`，格式：\n\n"
        "```json\n"
        '{{"request_id": "...", "artifacts": {{"outline.json": '
        '{{"title": "...", "sections": [{{"id": "intro", "title": "引言", '
        '"summary": "...", "source_keys": ["..."]}}]}}}}}}\n'
        "```\n\n"
        "section.id 只能包含字母、数字、下划线和短横线。\n"
    ),
    "draft_section.md": (
        "# 撰写分节草稿\n\n"
        "根据 `outline.json` 和 `evidence.jsonl` 撰写本段。\n\n"
        "写入 `provenance/{stage}/result.json`，格式：\n\n"
        "```json\n"
        '{{"request_id": "...", "artifacts": {{"draft_sections/{section_id}.md": '
        '"## {section_title}\\n\\n正文…\\n\\n[cite:KEY1, KEY2]"}}}}\n'
        "```\n\n"
        "引用只允许来自 `papers.jsonl` 的 paper_key。\n"
    ),
}
