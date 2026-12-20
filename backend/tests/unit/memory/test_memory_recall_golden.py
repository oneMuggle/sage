"""M1 记忆优化：golden set 离线召回基线（v2 乘性排序 vs legacy 加性排序）。"""

from __future__ import annotations

import pytest

from backend.memory.eval.recall_benchmark import (
    load_golden_set,
    run_golden_benchmark,
)

pytestmark = pytest.mark.unit


def test_golden_set_shape():
    golden = load_golden_set()
    assert golden["memories"]
    assert golden["queries"]
    keys = {m["key"] for m in golden["memories"]}
    assert len(keys) == len(golden["memories"])  # key 唯一
    for q in golden["queries"]:
        assert q["query"]
        assert q["relevant"]
        assert set(q["relevant"]) <= keys


def test_v2_ranking_beats_legacy_on_golden_set():
    """乘性排序（相关性主导）在 golden set 上不劣于旧加性排序，且达基线。"""
    results = run_golden_benchmark()
    v2, legacy = results["v2"], results["legacy"]
    assert v2["mrr"] >= legacy["mrr"]
    assert v2["ndcg@5"] >= legacy["ndcg@5"]
    assert v2["recall@1"] >= legacy["recall@1"]
    # 基线门槛：golden set 夹具刻意设置"高重要不相关干扰项"，
    # 相关性主导的 v2 必须把它压下去
    assert v2["mrr"] >= 0.9
    assert v2["recall@1"] >= 0.9
