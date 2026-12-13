"""recall_pruner 单元测试。

覆盖：
- prune_for_context: 短内容原样返回
- prune_for_context: 长内容 head/middle/tail 裁剪
- _extract_key_sentences: 密度选句
- prune_recall_results: 批量裁剪
"""

from __future__ import annotations

from backend.memory.recall_pruner import (
    _extract_key_sentences,
    _score_sentence,
    prune_for_context,
    prune_recall_results,
)


class TestPruneForContext:
    def test_short_content_unchanged(self):
        content = "短内容，不需要裁剪。"
        assert prune_for_context(content, 500) == content

    def test_empty_content(self):
        assert prune_for_context("", 200) == ""
        assert prune_for_context(None, 200) == ""

    def test_zero_budget(self):
        assert prune_for_context("hello", 0) == ""

    def test_long_content_has_trim_marker(self):
        content = "A" * 100 + "B" * 100 + "C" * 100
        result = prune_for_context(content, 150)
        assert "已裁剪" in result
        assert len(result) <= len(content)

    def test_preserves_head_and_tail(self):
        content = "HEAD_SECTION_" + "X" * 200 + "_TAIL_SECTION"
        result = prune_for_context(content, 100)
        assert "HEAD_SECTION" in result
        assert "TAIL_SECTION" in result

    def test_never_exceeds_budget(self):
        """裁剪器契约 —— 返回长度必须 <= budget_chars。"""
        content = "开头。" + "填充内容。" * 100 + "结尾限定语。"
        for budget in (60, 100, 200, 500):
            result = prune_for_context(content, budget)
            assert len(result) <= budget, f"budget={budget} len={len(result)}"


class TestScoreSentence:
    def test_digit_scores(self):
        assert _score_sentence("version 3.14 released") >= 1

    def test_negation_scores(self):
        assert _score_sentence("不能使用 ruff 格式化") >= 1

    def test_uppercase_scores(self):
        assert _score_sentence("use HTTP API") >= 1

    def test_plain_sentence_low_score(self):
        assert _score_sentence("这是一句普通的话") == 0


class TestExtractKeySentences:
    def test_empty_text(self):
        assert _extract_key_sentences("", 100) == ""

    def test_zero_budget(self):
        assert _extract_key_sentences("hello world", 0) == ""

    def test_selects_high_density_first(self):
        # 句子切分会在 "v2.0" 的 "." 处断句 —— 断言 "v2" 而非 "v2.0"
        text = "普通句子。版本 v2.0 发布。另一句普通的话。"
        result = _extract_key_sentences(text, 30)
        assert "v2" in result

    def test_respects_budget(self):
        text = "短句。另一句。第三句内容比较长一些。"
        result = _extract_key_sentences(text, 10)
        assert len(result) <= 10


class TestPruneRecallResults:
    def test_empty_list(self):
        assert prune_recall_results([]) == []

    def test_non_dict_items_passed_through(self):
        items = ["string_item", 42]
        assert prune_recall_results(items) == items

    def test_prunes_content_field(self):
        items = [{"content": "A" * 500, "id": "1"}]
        result = prune_recall_results(items, budget_per_item=100)
        assert len(result) == 1
        assert len(result[0]["content"]) < 500
        assert result[0]["id"] == "1"

    def test_does_not_mutate_original(self):
        items = [{"content": "A" * 500, "id": "1"}]
        original_content = items[0]["content"]
        prune_recall_results(items, budget_per_item=100)
        assert items[0]["content"] == original_content

    def test_custom_content_key(self):
        items = [{"text": "A" * 500, "id": "1"}]
        result = prune_recall_results(items, budget_per_item=100, content_key="text")
        assert len(result[0]["text"]) < 500
