"""P1: 质量候选全库打分 60s TTL 缓存。"""
from __future__ import annotations

from typing import Any, Dict, List

import pytest

from backend.api import legacy_memory_quality_routes as routes


@pytest.fixture(autouse=True)
def _clear_candidate_cache():
    routes._invalidate_quality_candidates_cache()
    yield
    routes._invalidate_quality_candidates_cache()


class _CountingStore:
    def __init__(self, rows: List[Dict[str, Any]]) -> None:
        self.rows = rows
        self.calls = 0
        self.db = None

    def get_all(self, limit: int = 2000):
        self.calls += 1
        return list(self.rows)


def _row(mid: str) -> Dict[str, Any]:
    return {
        "id": mid,
        "content": "旧的低价值记忆",
        "importance": 1,
        "created_at": 0,
        "access_count": 0,
    }


def test_second_call_within_ttl_hits_cache(monkeypatch) -> None:
    store = _CountingStore([_row("m1"), _row("m2")])

    class _MM:
        episodic = store
        semantic = _CountingStore([])

    monkeypatch.setattr(routes, "get_memory_manager", lambda: _MM())
    monkeypatch.setattr(routes, "attach_feedback", lambda db, items: None)
    routes._invalidate_quality_candidates_cache()

    routes.get_quality_candidates(limit=10, threshold=0.55)
    routes.get_quality_candidates(limit=10, threshold=0.55)

    assert store.calls == 1


def test_invalidation_forces_rescan(monkeypatch) -> None:
    store = _CountingStore([_row("m1")])

    class _MM:
        episodic = store
        semantic = _CountingStore([])

    monkeypatch.setattr(routes, "get_memory_manager", lambda: _MM())
    monkeypatch.setattr(routes, "attach_feedback", lambda db, items: None)
    routes._invalidate_quality_candidates_cache()

    routes.get_quality_candidates(limit=10, threshold=0.55)
    routes._invalidate_quality_candidates_cache()
    routes.get_quality_candidates(limit=10, threshold=0.55)

    assert store.calls == 2


# ---------- P4: 候选分位预算 ----------


def _low_rows(n: int) -> List[Dict[str, Any]]:
    return [_row(f"low{i}") for i in range(n)]


def test_max_ratio_trims_candidates_to_budget(monkeypatch) -> None:
    """50 条全低质 → ratio 0.1 时预算 ceil(50*0.1)=5 条。"""
    store = _CountingStore(_low_rows(50))

    class _MM:
        episodic = store
        semantic = _CountingStore([])

    monkeypatch.setattr(routes, "get_memory_manager", lambda: _MM())
    monkeypatch.setattr(routes, "attach_feedback", lambda db, items: None)
    routes._invalidate_quality_candidates_cache()

    result = routes.get_quality_candidates(limit=50, threshold=0.55, max_ratio=0.1)

    assert result["total"] == 5
    assert len(result["items"]) == 5
    assert result["max_ratio"] == 0.1


def test_max_ratio_zero_keeps_legacy_behavior(monkeypatch) -> None:
    """ratio 缺省/0 = 不限，候选集合与 P1 口径一致。"""
    store = _CountingStore(_low_rows(50))

    class _MM:
        episodic = store
        semantic = _CountingStore([])

    monkeypatch.setattr(routes, "get_memory_manager", lambda: _MM())
    monkeypatch.setattr(routes, "attach_feedback", lambda db, items: None)
    routes._invalidate_quality_candidates_cache()

    result = routes.get_quality_candidates(limit=100, threshold=0.55)

    assert result["total"] == 50
    assert result["max_ratio"] == 0.0


def test_max_ratio_is_part_of_cache_key(monkeypatch) -> None:
    """不同 ratio 不得复用同一缓存条目。"""
    store = _CountingStore(_low_rows(20))

    class _MM:
        episodic = store
        semantic = _CountingStore([])

    monkeypatch.setattr(routes, "get_memory_manager", lambda: _MM())
    monkeypatch.setattr(routes, "attach_feedback", lambda db, items: None)
    routes._invalidate_quality_candidates_cache()

    routes.get_quality_candidates(limit=10, threshold=0.55)
    routes.get_quality_candidates(limit=10, threshold=0.55, max_ratio=0.1)

    assert store.calls == 2
