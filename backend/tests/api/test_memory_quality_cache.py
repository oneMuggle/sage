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
