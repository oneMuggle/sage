"""Task 3.3 —— 记忆质量评分器单元测试。

评分器给每条记忆算 0-1 分（清晰度 / 重要性 / 新鲜度 / 使用频率 /
独特性），并给出"该不该清理"的判定。两个条件缺一不可：质量分低 **且**
长期未被访问 —— 只看质量分会误伤"刚建好还没被检索到"的记忆。

时间戳约定：DB 里一律毫秒（``int(time.time() * 1000)``），历史脏数据
可能是秒级，经 ``scoring._as_millis`` 归一。
"""

from __future__ import annotations

import pytest

from backend.memory.quality_scorer import (
    LOW_QUALITY_THRESHOLD,
    MAX_CORPUS,
    STALE_DAYS,
    USAGE_SATURATION,
    WEIGHTS,
    MemoryQualityScorer,
    apply_candidate_budget,
    find_duplicate_leaders,
)

pytestmark = pytest.mark.unit

NOW_MS = 1_800_000_000_000
DAY_MS = 86_400_000


def _mem(**overrides):
    row = {
        "id": "m1",
        "content": "用户偏好使用 Python 编写后端服务",
        "importance": 6,
        "created_at": NOW_MS,
        "accessed_at": NOW_MS,
        "access_count": 5,
    }
    row.update(overrides)
    return row


def _scorer(corpus=None) -> MemoryQualityScorer:
    return MemoryQualityScorer(corpus=corpus or [], now_ms=NOW_MS)


# ---------- 权重 ----------


def test_weights_sum_to_one() -> None:
    assert sum(WEIGHTS.values()) == pytest.approx(1.0)


# ---------- 清晰度 ----------


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("", 0.0),
        ("嗯", 0.2),  # 少于 4 字 → 残缺
        ("用户偏好简洁回答", 1.0),  # 理想长度
        ("x" * 265, 0.75),  # 线性衰减中点
        ("x" * 500, 0.5),  # 衰减下限
        ("x" * 1000, 0.0),  # 超长继续衰减
        ("用户喜欢简洁回答...", 0.5),  # 截断痕迹 → 减半
        ("嗯...", 0.1),  # 残缺 + 截断叠加
    ],
)
def test_clarity(content: str, expected: float) -> None:
    assert MemoryQualityScorer._score_clarity(content) == pytest.approx(expected)


# ---------- 重要性 ----------


@pytest.mark.parametrize(
    ("importance", "expected"),
    [(10, 1.0), (5, 0.5), (1, 0.1), (0, 0.0), (-5, 0.0), ("bad", 0.0), (None, 0.0)],
)
def test_importance(importance, expected: float) -> None:
    assert MemoryQualityScorer._score_importance(
        {"importance": importance}
    ) == pytest.approx(expected)


# ---------- 新鲜度 ----------


def test_recency_decays_by_half_life() -> None:
    scorer = _scorer()
    assert scorer._score_recency(_mem()) == pytest.approx(1.0)
    older = _mem(created_at=NOW_MS - 60 * DAY_MS)
    assert scorer._score_recency(older) == pytest.approx(0.5)
    very_old = _mem(created_at=NOW_MS - 180 * DAY_MS)
    assert scorer._score_recency(very_old) == pytest.approx(0.125)


def test_recency_normalizes_second_level_timestamps() -> None:
    """遗留秒级时间戳归一后按同一半衰期计算，不会因单位错判为远古。"""
    scorer = _scorer()
    row = _mem(created_at=NOW_MS // 1000 - 30 * 86_400)
    assert scorer._score_recency(row) == pytest.approx(0.5 ** (30 / 60), abs=1e-3)


def test_recency_missing_timestamp_is_zero() -> None:
    assert _scorer()._score_recency({}) == 0.0


# ---------- 使用频率 ----------


@pytest.mark.parametrize(
    ("count", "expected"),
    [(0, 0.0), (5, 0.5), (USAGE_SATURATION, 1.0), (100, 1.0), (-3, 0.0), (None, 0.0)],
)
def test_usage(count, expected: float) -> None:
    assert MemoryQualityScorer._score_usage(
        {"access_count": count}
    ) == pytest.approx(expected)


# ---------- 独特性 ----------


def test_uniqueness_without_corpus_is_neutral() -> None:
    """无法判断时不惩罚 —— 否则空库/单条记忆会被无端判低分。"""
    assert _scorer()._score_uniqueness(_mem()) == 1.0


def test_uniqueness_penalizes_exact_duplicate() -> None:
    row = _mem(id="m1")
    corpus = [_mem(id="m2")]  # 同内容、不同 id
    assert _scorer(corpus)._score_uniqueness(row) == pytest.approx(0.0)


def test_uniqueness_ignores_self() -> None:
    row = _mem(id="m1")
    assert _scorer([row])._score_uniqueness(row) == pytest.approx(1.0)


def test_uniqueness_unrelated_content_scores_high() -> None:
    row = _mem(id="m1")
    corpus = [_mem(id="m2", content="猫在窗台上睡着了")]
    assert _scorer(corpus)._score_uniqueness(row) > 0.8


def test_corpus_is_capped() -> None:
    corpus = [
        {"id": f"c{i}", "content": f"完全不同的话题编号{i}"}
        for i in range(MAX_CORPUS + 50)
    ]
    scorer = _scorer(corpus)
    assert len(scorer._corpus) == MAX_CORPUS


# ---------- 汇总 ----------


def test_score_is_weighted_breakdown() -> None:
    scorer = _scorer()
    row = _mem()
    breakdown = scorer.score_breakdown(row)
    expected = sum(WEIGHTS[key] * value for key, value in breakdown.items())
    assert scorer.calculate_quality_score(row) == pytest.approx(expected)


@pytest.mark.parametrize(
    "row",
    [
        {},
        _mem(),
        _mem(importance=0, content="", created_at=0, access_count=0),
        _mem(importance=10, content="x" * 1000, access_count=99),
    ],
)
def test_score_always_in_unit_range(row) -> None:
    assert 0.0 <= _scorer().calculate_quality_score(row) <= 1.0


# ---------- 距上次访问 ----------


def test_days_since_access_prefers_access_time() -> None:
    row = _mem(
        created_at=NOW_MS - 300 * DAY_MS,
        accessed_at=NOW_MS - 10 * DAY_MS,
    )
    assert _scorer().days_since_access(row) == pytest.approx(10.0)


def test_days_since_access_falls_back_to_created() -> None:
    row = _mem(created_at=NOW_MS - 120 * DAY_MS, accessed_at=None)
    assert _scorer().days_since_access(row) == pytest.approx(120.0)


def test_days_since_access_without_timestamps_is_infinite() -> None:
    assert _scorer().days_since_access({}) == float("inf")


# ---------- 清理判定 ----------


def _bad_stale(**overrides):
    row = _mem(
        id="bad",
        content="嗯...",
        importance=1,
        created_at=NOW_MS - 200 * DAY_MS,
        accessed_at=None,
        access_count=0,
    )
    row.update(overrides)
    return row


def test_should_delete_low_quality_and_stale() -> None:
    scorer = _scorer()
    row = _bad_stale()
    assert scorer.calculate_quality_score(row) < LOW_QUALITY_THRESHOLD
    assert scorer.days_since_access(row) > STALE_DAYS
    assert scorer.should_delete(row) is True


def test_should_not_delete_low_quality_but_recent() -> None:
    """刚建好还没被检索到的记忆天然 access_count=0 —— 不能只看质量分。"""
    row = _bad_stale(created_at=NOW_MS, accessed_at=NOW_MS)
    assert _scorer().should_delete(row) is False


def test_should_not_delete_valuable_but_stale() -> None:
    row = _mem(
        id="good",
        content="用户偏好使用 Python 编写后端服务并强制要求类型注解",
        importance=9,
        created_at=NOW_MS - 400 * DAY_MS,
        accessed_at=None,
        access_count=10,
    )
    assert _scorer().should_delete(row) is False


# ---------- 诊断接口 ----------


def test_rank_lowest_orders_and_limits() -> None:
    rows = [
        _mem(id="high", importance=10, access_count=10),
        _bad_stale(id="bad"),
        _mem(id="mid", importance=5, access_count=2),
    ]
    ranked = _scorer().rank_lowest(rows, limit=2)
    assert [mid for mid, _score in ranked] == ["bad", "mid"]
    assert ranked[0][1] <= ranked[1][1]


# ---------- 近重复分组 ----------


def test_duplicate_leader_is_the_best_copy() -> None:
    """组长 = 组内最优的一条（更重 / 更常访问 / 更新鲜）。"""
    content = "用户在项目中强制要求所有 Python 代码使用 ruff 格式化"
    rows = [
        _mem(id="weak", content=content, importance=1, access_count=0),
        _mem(id="best", content=content, importance=9, access_count=7),
        _mem(id="mid", content=content, importance=5, access_count=2),
    ]

    leaders = find_duplicate_leaders(rows)

    assert leaders["best"] == "best"
    assert leaders["mid"] == "best"
    assert leaders["weak"] == "best"


def test_duplicate_leader_prefers_fresher_when_importance_ties() -> None:
    """重要性 / 访问次数持平时，更新鲜的那条当组长。"""
    content = "部署脚本需要先执行数据库迁移再启动服务"
    rows = [
        _mem(
            id="older",
            content=content,
            importance=6,
            access_count=3,
            created_at=NOW_MS - 10 * DAY_MS,
        ),
        _mem(
            id="newer",
            content=content,
            importance=6,
            access_count=3,
            created_at=NOW_MS,
        ),
    ]

    leaders = find_duplicate_leaders(rows)

    assert leaders["newer"] == "newer"
    assert leaders["older"] == "newer"


def test_duplicate_leader_normalizes_second_level_timestamps() -> None:
    """遗留秒级 created_at 归一后才参与"更新鲜"比较。

    不归一时秒级值(~1.8e9)永远小于毫秒值(~1.8e12)，更新鲜的那条反而
    被当成副本删掉。
    """
    content = "备份策略按周轮换，保留最近四周的快照"
    rows = [
        _mem(
            id="legacy_newer",
            content=content,
            importance=6,
            access_count=3,
            created_at=NOW_MS // 1000 + 3600,  # 秒级，且比下面那条更新
        ),
        _mem(
            id="millis_older",
            content=content,
            importance=6,
            access_count=3,
            created_at=NOW_MS,
        ),
    ]

    leaders = find_duplicate_leaders(rows)

    assert leaders["legacy_newer"] == "legacy_newer"
    assert leaders["millis_older"] == "legacy_newer"


def test_duplicate_leader_maps_unique_memory_to_itself() -> None:
    """没有近重复的记忆映射到自己 —— 它不是任何副本。"""
    rows = [
        _mem(id="a", content="用户偏好使用 Python 编写后端服务"),
        _mem(id="b", content="项目发布日期是下周五"),
    ]

    leaders = find_duplicate_leaders(rows)

    assert leaders == {"a": "a", "b": "b"}


def test_default_threshold_is_calibrated() -> None:
    """2026-12-10 校准：0.4 在真实分布下不可达，改为 0.55。"""
    assert LOW_QUALITY_THRESHOLD == 0.55


def test_feedback_up_boosts_and_down_penalises() -> None:
    base = _mem(id="a", content="用户偏好使用 Python 编写后端服务")
    up = dict(base, user_feedback="up")
    down = dict(base, user_feedback="down")
    scorer = _scorer()
    assert scorer.calculate_quality_score(up) > scorer.calculate_quality_score(base)
    assert scorer.calculate_quality_score(down) < scorer.calculate_quality_score(base)


def test_feedback_up_never_auto_deleted() -> None:
    row = _mem(
        id="a",
        content="很短的旧记忆",
        importance=1,
        created_at=NOW_MS - 400 * DAY_MS,
        accessed_at=NOW_MS - 400 * DAY_MS,
        user_feedback="up",
    )
    assert _scorer().should_delete(row) is False


# ---------- P4: 候选分位预算 ----------


def _cands(n: int) -> list:
    return [{"id": f"c{i}", "quality_score": 0.1 + i * 0.01} for i in range(n)]


def test_candidate_budget_unlimited_when_ratio_zero() -> None:
    cands = _cands(5)
    assert apply_candidate_budget(cands, library_size=100, max_ratio=0.0) == cands
    assert apply_candidate_budget(cands, library_size=100, max_ratio=-1.0) == cands


def test_candidate_budget_trims_to_ratio() -> None:
    cands = _cands(30)
    kept = apply_candidate_budget(cands, library_size=200, max_ratio=0.1)
    assert len(kept) == 20  # ceil(200 * 0.1)
    assert [c["id"] for c in kept] == [c["id"] for c in cands[:20]]


def test_candidate_budget_small_library_keeps_at_least_one() -> None:
    cands = _cands(3)
    kept = apply_candidate_budget(cands, library_size=5, max_ratio=0.1)  # ceil(0.5)=1
    assert len(kept) == 1


def test_candidate_budget_never_exceeds_available() -> None:
    cands = _cands(4)
    kept = apply_candidate_budget(cands, library_size=860, max_ratio=0.5)
    assert len(kept) == 4


def test_candidate_budget_empty_library() -> None:
    assert apply_candidate_budget(_cands(2), library_size=0, max_ratio=0.1) == []
